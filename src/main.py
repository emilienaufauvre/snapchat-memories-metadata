import datetime
import urllib.parse
import dateutil.parser
import io
import os
import json
import subprocess
import time
import traceback
import requests
import click
import PIL.Image
import piexif


@click.command()
@click.argument("data_file", type=click.Path(exists=True))
@click.option("--output-dir", "-o", default="downloads", help="Directory to save medias.")
@click.option("--overlay-dir", "-l", default=None, help="Directory where are stored overlay medias.")
def download_memories(data_file: str, output_dir: str, overlay_dir: str) -> None:
    """
    Download media and embed metadata from a Snapchat memories JSON file.
    If specified, add overlay images from the memories directory.
    """
    data = _prepare(data_file, output_dir, overlay_dir)

    for idx, media in enumerate(data["Saved Media"], start=1):
        _download_memory(idx, media, output_dir, overlay_dir)


def _prepare(data_file: str, output_dir: str, overlay_dir: str | None) -> dict | None:
    try:
        with open(data_file, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        click.echo("Error: cannot open the data file.")
        raise click.Abort()

    if overlay_dir and not os.path.exists(overlay_dir):
        click.echo("Error: the specified overlay directory does not exist.")
        raise click.Abort()

    if overlay_dir and not os.path.isdir(overlay_dir):
        click.echo("Error: the specified overlay directory is not a directory.")
        raise click.Abort()

    if "Saved Media" not in data or not isinstance(data["Saved Media"], list):
        click.echo("Error: dat file does not contain 'Saved Media' list.")
        raise click.Abort()

    try:
        os.makedirs(output_dir, exist_ok=True)
    except Exception:
        click.echo("Error: cannot create output directory.")
        raise click.Abort()

    return data


def _download_memory(
        index: int,
        media: dict,
        output_dir: str,
        overlay_dir: str,
) -> None:
    date_str = media.get("Date", "unknown_date")
    location = media.get("Location", "")
    media_type = media.get("Media Type", "unknown").lower()
    url = media.get("Download Link")

    if not url:
        click.echo(f"[{index}] Failed: no associated URL.", err=True)
        return

    if not (download_url := _get_download_url(url)):
        click.echo(f"[{index}] Failed: unable to fetch download URL.", err=True)
        return

    if not (dt := _extract_datetime(date_str)):
        click.echo(f"[{index}] Failed: invalid datetime.", err=True)
        return

    if not (mid := _extract_mid(url)):
        click.echo(f"[{index}] Failed: unable to retrieve MID.", err=True)
        return

    if not (data := _download_media(download_url)):
        click.echo(f"[{index}] Failed: invalid url.", err=True)
        return

    overlay_media_path = _extract_overlay_media(overlay_dir, mid)
    output_media_path = os.path.join(output_dir, f"{dt.strftime("%Y%m%d_%H%M%S")}_{index}")

    if exception := _write_media_with_metadata(
            media_type,
            data,
            output_media_path,
            overlay_media_path,
            dt,
            location,
            download_url,
    ):
        click.echo(f"[{index}] Failed: to write media with metadata.", err=True)
        click.echo(traceback.format_exception(exception), err=True)
        return

    click.echo(f"[{index}] Done! {output_media_path}")


def _get_download_url(url: str, max_retries: int = 3) -> str | None:
    body = {}
    headers = {"Content-Type": "application/x-www-form-urlencoded"}

    for attempt in range(max_retries):
        try:
            resp = requests.post(url, data=body, headers=headers, timeout=10)
            if resp.status_code == 200:
                return resp.text.strip()
            else:
                time.sleep(1)
        except Exception:
            time.sleep(1)
    return None


def _extract_datetime(date_str: str) -> datetime.datetime | None:
    try:
        dt = dateutil.parser.parse(date_str)
        return dt.astimezone()
    except Exception as e:
        click.echo(traceback.format_exception(e), err=True)
        return None


def _extract_mid(url: str) -> str | None:
    try:
        parsed_url = urllib.parse.urlparse(url)
        query_params = urllib.parse.parse_qs(parsed_url.query)
        return query_params.get("mid", [None])[0]
    except Exception as e:
        click.echo(traceback.format_exception(e), err=True)
        return None


def _download_media(url: str) -> bytes | None:
    try:
        r = requests.get(url, stream=True)
        r.raise_for_status()
        return r.content
    except Exception as e:
        click.echo(f"{e}", err=True)
        return None


def _extract_overlay_media(overlay_dir: str | None, mid: str) -> str | None:
    if not overlay_dir:
        return None
    for file_name in os.listdir(overlay_dir):
        file_path = os.path.join(overlay_dir, file_name)
        if mid in file_name and "overlay" in file_name and os.path.isfile(file_path):
            return file_path
    return None


def _write_media_with_metadata(
        media_type: str,
        data: bytes,
        output_path: str,
        overlay_path: str | None,
        dt: datetime.datetime,
        location: str,
        download_url: str,
) -> None | Exception:
    try:
        if media_type == "image":
            _write_image_with_metadata(
                data,
                output_path + ".jpg",
                overlay_path,
                dt,
                location,
                download_url,
            )
        elif media_type == "video":
            _write_video_with_metadata(
                data,
                output_path + ".mp4",
                overlay_path,
                dt,
                location,
                download_url,
            )
        else:
            _write_unknown(
                data,
                output_path + ".unknown",
            )
    except Exception as e:
        return e


def _write_image_with_metadata(
        data: bytes,
        image_path: str,
        overlay_path: str | None,
        dt: datetime.datetime,
        location: str,
        url: str,
) -> None:
    img = PIL.Image.open(io.BytesIO(data)).convert("RGBA")

    if overlay_path:
        overlay_img = PIL.Image.open(overlay_path).convert("RGBA")
        overlay_img = overlay_img.resize(img.size)
        img = PIL.Image.alpha_composite(img, overlay_img)

    # Remove alpha for JPEG.
    img = img.convert("RGB")

    # Add metadata.
    exif_dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
    if dt:
        exif_date = dt.strftime("%Y:%m:%d %H:%M:%S")
        exif_dict["0th"][piexif.ImageIFD.DateTime] = exif_date.encode()
        exif_dict["Exif"][piexif.ExifIFD.DateTimeOriginal] = exif_date.encode()
        exif_dict["Exif"][piexif.ExifIFD.DateTimeDigitized] = exif_date.encode()
    if "Latitude" in location and "Longitude" in location:
        coordinates = location.split(":")[1].strip()
        lat, lon = [float(x) for x in coordinates.split(",")]
        exif_dict["GPS"][piexif.GPSIFD.GPSLatitude] = _coordinate_to_degrees(lat)
        exif_dict["GPS"][piexif.GPSIFD.GPSLatitudeRef] = b"N" if lat >= 0 else b"S"
        exif_dict["GPS"][piexif.GPSIFD.GPSLongitude] = _coordinate_to_degrees(lon)
        exif_dict["GPS"][piexif.GPSIFD.GPSLongitudeRef] = b"E" if lon >= 0 else b"W"
    exif_dict["0th"][piexif.ImageIFD.ImageDescription] = url.encode()
    exif_bytes = piexif.dump(exif_dict)

    img.save(
        image_path,
        "jpeg",
        quality=95,      # No quality loss.
        subsampling=0,    # No chroma subsampling.
        exif=exif_bytes,
    )


def _write_video_with_metadata(
        data: bytes,
        video_path: str,
        overlay_path: str | None,
        dt: datetime.datetime,
        location: str,
        url: str,
) -> None:
    temp_path = video_path + ".tmp"
    with open(temp_path, "wb") as f:
        f.write(data)

    ffmpeg_args = ["ffmpeg", "-i", temp_path]

    if overlay_path:
        # Resize the overlay image to match video size.
        overlay_img = PIL.Image.open(overlay_path).convert("RGBA")
        video_width, video_height = _get_video_size(temp_path)
        overlay_img = overlay_img.resize((video_width, video_height))
        resized_overlay_path = overlay_path + ".resized.png"
        overlay_img.save(resized_overlay_path)
        # Add it on top of the video.
        ffmpeg_args += [
            "-i", resized_overlay_path,
            "-filter_complex", "[0:v][1:v]overlay=0:0",
        ]

    # Keep the original video.
    ffmpeg_args += [
        "-c:v", "libx264",
        "-crf", "18",           # No quality loss.
        "-preset", "slow",      # Better compression.
        "-c:a", "copy"          # Keep original audio.
    ]

    # Add metadata.
    if dt:
        iso_date = dt.strftime("%Y-%m-%dT%H:%M:%S")
        ffmpeg_args += ["-metadata", f"creation_time={iso_date}"]
    if "Latitude" in location and "Longitude" in location:
        coordinates = location.split(":")[1].strip()
        lat, lon = [float(c.strip()) for c in coordinates.split(",")]

        lat_str = f"{lat:+.4f}"
        lon_str = f"{lon:+.4f}"
        loc_str = f"{lat_str}{lon_str}"

        ffmpeg_args += [
            "-metadata", f"location={loc_str}",
            "-metadata", f"location-eng={loc_str}",
        ]
    ffmpeg_args += ["-metadata", f"url={url}"]
    ffmpeg_args += ["-movflags", "use_metadata_tags", video_path, "-y"]

    subprocess.run(ffmpeg_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.remove(temp_path)


def _write_unknown(data: bytes, media_filename: str) -> None:
    with open(media_filename, "wb") as f:
        f.write(data)


def _coordinate_to_degrees(value) -> (int, int, int):
    # Convert decimal coordinates into EXIF degrees format.
    deg = int(abs(value))
    min_ = int((abs(value) - deg) * 60)
    sec = int(((abs(value) - deg) * 60 - min_) * 60 * 100)
    return (deg, 1), (min_, 1), (sec, 100)

def _get_video_size(video_path: str) -> tuple[int, int]:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "json",
        video_path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    info = json.loads(result.stdout)
    w = info["streams"][0]["width"]
    h = info["streams"][0]["height"]
    return w, h


if __name__ == "__main__":
    download_memories()
