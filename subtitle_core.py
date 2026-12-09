from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unicodedata
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from threading import Event
from typing import Callable, Iterator, Protocol


VIDEO_TYPES = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".wmv", ".webm", ".mpg", ".mpeg", ".ts", ".m2ts", ".flv"}
TEXT_TYPES = {".srt", ".ass", ".ssa", ".vtt"}
SUBTITLE_TYPES = TEXT_TYPES | {".idx", ".sub", ".sup", ".smi", ".ttml"}
PERSIAN_CODES = {"fa", "fas", "per", "prs", "farsi", "persian", "farsi persian", "فارسی"}
UNKNOWN = "نامشخص"
YES = "دارد"
NO = "ندارد"
DOWNLOADED = "دریافت شد"
APPROXIMATE_RELEASE = "نزدیک‌ترین نسخه"
FAILED = "دریافت نشد"
EXISTING = "از قبل فارسی داشت"
NOT_REVIEWED = "بررسی کامل نشد"
MAX_SUBTITLE_SIZE = 3 * 1024 * 1024
EPISODE = re.compile(r"(?<![a-z0-9])(?:s(\d{1,2})[ ._-]*e(\d{1,3})|(\d{1,2})x(\d{1,3}))(?!\d)", re.I)
EXTRA_EPISODE = re.compile(r"^[ ._-]*(?:e\d{1,3}\b|-\d{2,3}\b)", re.I)
YEAR = re.compile(r"(?<![a-z0-9])(?:19\d{2}|20\d{2})(?![a-z0-9])", re.I)
RESOLUTION = re.compile(r"\b(?:2160p|1080p|1080i|720p|480p|4k)\b", re.I)
RELEASE_SOURCE = re.compile(r"\b(?:web[ ._-]?(?:dl|rip)|blu[ ._-]?ray|b[dr][ ._-]?rip|hdtv|dvd[ ._-]?rip|remux|webrip|web)\b", re.I)
RELEASE_TECH = re.compile(r"\b(?:x26[45]|h[ ._-]?26[45]|hevc|av1|aac|ddp?|dts)\b", re.I)
RELEASE_NOTES = re.compile(r"\b(?:extended|unrated|directors?[ '’.-]*cut|theatrical|repack|proper|imax|remastered|uncut)\b", re.I)
IGNORED_GROUPS = {"30nama", "sample", "proper", "repack", "hdr", "sdr", "hevc", "x264", "x265", "av1", "dual", "h264", "h265", "farsi", "persian"}
SIDE_SUFFIX = re.compile(r"^(?:[a-z]{2,3}(?:[-_][a-z]{2,4})?|farsi[._ -]?persian|persian|farsi|فارسی|forced|sdh|hi|default|[12])(?:[. -]+(?:forced|sdh|hi|default|[12]))*$", re.I)
TIME_ARROW = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?[,.]\d{3}\s*-->\s*\d{1,2}:\d{2}(?::\d{2})?[,.]\d{3}")
ASS_LINE = re.compile(r"^Dialogue:\s*[^,]*,\d+:\d{2}:\d{2}\.\d{1,3},\d+:\d{2}:\d{2}\.\d{1,3},", re.M)
PERSIAN_WORD = re.compile(r"(?<!\w)(?:این|اون|برای|باید|اینجا|آره|چیزی|چرا|خیلی|خودم|برو|بهم|شما|آنها|منو|چطور|باشه|داره|نیست|هست|شده|کرده|گفت|می[‌ ](?:شه|شود|کنه|کنم|کرد|دونم|تواند)|نمی[‌ ]\w+)(?!\w)")


def normalized(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    value = value.translate(str.maketrans({"’": "", "'": "", "ي": "ی", "ك": "ک"}))
    return " ".join(re.findall(r"[^\W_]+", value))


def is_persian_label(value: str) -> bool:
    value = normalized(value)
    return value in PERSIAN_CODES or value in {"fa ir", "fa af", "fas ir", "per ir"}


def episode_pairs(value: str) -> set[tuple[int, int]]:
    return {
        (int(match[1] or match[3]), int(match[2] or match[4]))
        for match in EPISODE.finditer(value.replace("_", "."))
    }


def has_multiple_episodes(value: str) -> bool:
    release = value.replace("_", ".")
    first = EPISODE.search(release)
    return bool(first and (EXTRA_EPISODE.match(release[first.end():]) or len(episode_pairs(release)) > 1))


def release_features(value: str) -> tuple[str, str, str]:
    value = value.replace("_", ".")
    resolution = RESOLUTION.search(value)
    sources = list(RELEASE_SOURCE.finditer(value))
    source = next((match for match in sources if resolution and match.start() > resolution.start()), None)
    if source is None:
        source = next((match for match in sources if match[0].casefold() != "web"), None)
    source_key = re.sub(r"[^a-z]", "", source[0].lower()) if source else ""
    group = ""
    tail_start = max((m.end() for m in (resolution, source) if m), default=0)
    if tail_start:
        tail = value[tail_start:]
        for token in reversed(re.split(r"[.\s\-\[\]()]+", tail)):
            token = token.casefold()
            if not token or token in IGNORED_GROUPS or re.fullmatch(r"(?:\d+|\d+ch|\d+mb|\d+gb|\d+bit|aac\d*|ac3|ddp?\d*)", token):
                continue
            if re.fullmatch(r"[a-z][a-z0-9]{2,24}", token):
                group = token
            break
    return source_key, resolution[0].lower() if resolution else "", group


@dataclass(frozen=True)
class Media:
    path: Path
    title: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    multi_episode: bool = False
    source: str = ""
    resolution: str = ""
    group: str = ""

    @property
    def episode_code(self) -> str:
        return f"S{self.season:02d}E{self.episode:02d}" if self.season is not None else ""


def parse_media(path: Path) -> Media:
    release = path.stem.replace("_", ".")
    ep = EPISODE.search(release)
    if ep:
        title_end = ep.start()
    else:
        technical = [m.start() for pattern in (RESOLUTION, RELEASE_TECH) if (m := pattern.search(release))]
        source = next((m for m in RELEASE_SOURCE.finditer(release) if m[0].casefold() != "web"), None)
        if source:
            technical.append(source.start())
        title_end = min(technical, default=len(release))
    title_part = release[:title_end].strip(" ._-()[]")
    years = [m for m in YEAR.finditer(title_part) if m.start() > 0]
    year = years[-1] if years and not title_part[years[-1].end():].strip(" ._-()[]") else None
    if year:
        title_part = title_part[:year.start()].strip(" ._-()[]")
    title = re.sub(r"\s+", " ", title_part.replace(".", " ")).strip() or path.stem
    if normalized(title) == "clarksons farm":
        title = "Clarkson's Farm"
    source, resolution, group = release_features(release)
    return Media(path, title, int(year[0]) if year else None, int(ep[1] or ep[3]) if ep else None,
                 int(ep[2] or ep[4]) if ep else None, has_multiple_episodes(release), source, resolution, group)


def decode_subtitle(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1256")


def has_persian_text(value: str) -> bool:
    # Persian-specific letters and common words distinguish Persian from Arabic reliably enough for a scan.
    letters = re.findall(r"[\u0621-\u063a\u0641-\u064a\u067e\u0686\u0698\u06a9\u06af\u06cc]", value)
    if not letters:
        return False
    latin = len(re.findall(r"[A-Za-z]", value))
    if len(letters) < max(12, latin / 4):
        return False
    value = value.translate(str.maketrans({"ي": "ی", "ك": "ک"}))
    return bool(PERSIAN_WORD.search(value) or len(re.findall(r"[پچژگ]", value)) >= 2)


def sidecar_language(video: Path, subtitle: Path) -> str | None:
    stem, candidate = video.stem.casefold(), subtitle.stem.casefold()
    if stem == candidate:
        suffix = ""
    elif candidate.startswith(stem) and candidate[len(stem):len(stem) + 1] in {".", "_", "-", " "}:
        suffix = candidate[len(stem) + 1:].strip()
        if not SIDE_SUFFIX.fullmatch(suffix):
            return None
    else:
        return None
    language = re.split(r"\.(?=forced|sdh|hi|default)|\s+(?=forced|sdh|hi|default)", suffix, maxsplit=1)[0]
    if is_persian_label(language):
        return "fa"
    if subtitle.suffix.lower() in TEXT_TYPES:
        try:
            with subtitle.open("rb") as file:
                if has_persian_text(decode_subtitle(file.read(131072))):
                    return "fa"
        except (OSError, UnicodeError):
            return "und"
    return language or "und"


@dataclass
class Record:
    media: Media
    external: list[tuple[Path, str]]
    embedded: list[str] | None
    error: str = ""
    sites: dict[str, str] = field(default_factory=dict)
    result: str = ""
    source: str = ""
    downloaded: Path | None = None
    download_reason: str = ""
    approximate_release: bool = False

    @property
    def has_persian(self) -> bool:
        return any(lang == "fa" for _, lang in self.external) or any(
            is_persian_label(lang) for lang in self.embedded or []
        )

    @property
    def any_status(self) -> str:
        if self.external or self.embedded:
            return YES
        return UNKNOWN if self.embedded is None else NO

    @property
    def persian_status(self) -> str:
        if self.has_persian:
            return YES
        if self.embedded is None or "und" in self.embedded or any(
            lang in {"und", "forced", "sdh", "hi", "default"} for _, lang in self.external
        ):
            return UNKNOWN
        return NO


def walk_folders(root: Path, stop: Event, progress: Callable) -> Iterator[tuple[Path, list[Path]]]:
    def failed(error: OSError) -> None:
        progress("log", f"خطای خواندن پوشه   {error}")

    for folder, directories, filenames in os.walk(root, onerror=failed):
        if stop.is_set():
            return
        parent = Path(folder)
        children = []
        for name in sorted(directories):
            path = parent / name
            try:
                if name.casefold() != "$recycle.bin" and not is_link(path.lstat()):
                    children.append(name)
            except OSError as error:
                failed(error)
        directories[:] = children
        yield parent, [parent / name for name in sorted(filenames, key=str.casefold)]


def is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def walk_media(root: Path, stop: Event, progress: Callable) -> list[tuple[Path, list[Path]]]:
    found = []
    for folder_count, (parent, paths) in enumerate(walk_folders(root, stop, progress), 1):
        sidecars = [path for path in paths if path.suffix.lower() in SUBTITLE_TYPES]
        found.extend((path, sidecars) for path in paths if path.suffix.lower() in VIDEO_TYPES)
        progress("discover", folder_count, len(found), str(parent))
    return found


def probe_embedded(path: Path, ffprobe: str | None) -> tuple[list[str] | None, str]:
    if not ffprobe:
        return None, "ffprobe در دسترس نیست"
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "s", "-show_entries",
             "stream_tags=language,title:stream=index", "-of", "json", "-i", str(path)],
            capture_output=True, timeout=10, check=True, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        languages = []
        for stream in json.loads(result.stdout).get("streams", []):
            tags = {key.casefold(): value for key, value in stream.get("tags", {}).items()}
            title = normalized(tags.get("title", ""))
            language = tags.get("language") or "und"
            if re.search(r"\b(?:farsi|persian|فارسی)\b", title):
                language = "fa"
            languages.append(language)
        return languages, ""
    except (OSError, subprocess.SubprocessError, ValueError):
        return None, "خواندن ترک‌های داخل ویدئو ممکن نبود"


@dataclass(frozen=True)
class Candidate:
    provider: str
    reference: str
    releases: tuple[str, ...]
    episode_verified: bool = False
    page: str = ""


class Provider(Protocol):
    name: str

    def search(self, media: Media) -> list[Candidate]: ...

    def download(self, candidate: Candidate) -> bytes: ...


def score_release(media: Media, release: str, episode_verified: bool = False, *, approximate: bool = False) -> int:
    pair = (media.season, media.episode)
    pairs = episode_pairs(release)
    if media.episode is not None and pairs and pair not in pairs:
        return -1
    if media.episode is None and pairs:
        return -1
    source, _, group = release_features(release)
    same_group = bool(media.group and group == media.group)
    source_family = {"web": "web", "webdl": "web", "webrip": "web", "bluray": "disc",
                     "brrip": "disc", "bdrip": "disc", "remux": "disc"}
    same_family = source_family.get(source, source) == source_family.get(media.source, media.source)
    variant = lambda value: {normalized(match[0]).replace(" ", "") for match in RELEASE_NOTES.finditer(value.replace("_", "."))}
    different_edition = (variant(media.path.stem) ^ variant(release)) - {"proper", "repack"}
    if not approximate and (different_edition or (source and media.source and not same_family)):
        return -1
    score = 25
    if media.episode is not None:
        if pair in pairs or episode_verified:
            score += 25
        elif not approximate:
            return 10
    if source and media.source and same_family:
        score += 37 if source == media.source else 16
    if approximate and not different_edition:
        score += 70
    if same_group:
        score += 32
    if media.resolution and media.resolution in RESOLUTION.findall(release.replace("_", ".").lower()):
        score += 8
    if re.search(r"\b(?:forced|foreign[ ._-]+parts)\b", release.replace("_", "."), re.I):
        score -= 24
    return score


def rank(media: Media, candidates: list[Candidate], *, approximate: bool = False) -> list[tuple[int, Candidate]]:
    ranked = []
    for candidate in candidates:
        score = max((score_release(media, release, candidate.episode_verified, approximate=approximate)
                     for release in candidate.releases or ("",)), default=-1)
        ranked.append((score, candidate))
    return sorted(ranked, key=lambda item: item[0], reverse=True)


def subtitle_payload(payload: bytes, media: Media, candidate: Candidate, *, approximate: bool = False) -> tuple[str, str]:
    episode_verified = candidate.episode_verified
    if approximate and media.episode is not None:
        tagged_releases = [release for release in candidate.releases if episode_pairs(release)]
        if tagged_releases:
            pair = (media.season, media.episode)
            episode_verified = any(episode_pairs(release) == {pair} and not has_multiple_episodes(release)
                                   for release in tagged_releases)
    files = []
    if zipfile.is_zipfile(io.BytesIO(payload)):
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            for item in archive.infolist():
                path = PurePosixPath(item.filename.replace("\\", "/"))
                if item.is_dir() or item.file_size > MAX_SUBTITLE_SIZE or path.suffix.lower() not in TEXT_TYPES:
                    continue
                if "__MACOSX" in path.parts or path.name.startswith("."):
                    continue
                pairs = episode_pairs(path.stem)
                pair = (media.season, media.episode)
                if pairs and pair not in pairs:
                    continue
                if media.episode is not None and has_multiple_episodes(path.stem):
                    continue
                files.append((path, pairs, item))
            if not files:
                raise ValueError("فایل زیرنویس مناسب داخل بسته نبود")
            scored = []
            for path, pairs, item in files:
                try:
                    raw = archive.read(item)
                    extension, contents = validated_text(raw, path.suffix.lower())
                except (RuntimeError, ValueError, OSError, zipfile.BadZipFile):
                    continue
                scored.append((bool(pairs), score_release(media, path.stem, episode_verified, approximate=approximate),
                               extension, contents))
            if scored:
                exact = [row for row in scored if row[0]]
                if media.episode is not None and not exact and (len(scored) != 1 or not episode_verified):
                    raise ValueError("شمارهٔ قسمت در فایل‌های بسته تأیید نشد")
                _, _, extension, contents = max(exact or scored, key=lambda row: (row[0], row[1], row[2] == ".srt"))
                return extension, contents
            raise ValueError("زیرنویس فارسی قابل خواندن در بسته نبود")
    if media.episode is not None and not episode_verified:
        raise ValueError("شمارهٔ قسمت تأیید نشد")
    return validated_text(payload)


def validated_text(raw: bytes, hint: str = "") -> tuple[str, str]:
    if not raw or len(raw) > MAX_SUBTITLE_SIZE:
        raise ValueError("اندازهٔ فایل زیرنویس معتبر نیست")
    value = decode_subtitle(raw).replace("\r\n", "\n").replace("\r", "\n")
    if ASS_LINE.search(value):
        extension = ".ssa" if hint == ".ssa" else ".ass"
        lines = "\n".join(line.split(",", 9)[-1] for line in value.splitlines() if line.startswith("Dialogue:"))
    elif TIME_ARROW.search(value):
        extension = ".vtt" if value.lstrip().startswith("WEBVTT") else ".srt"
        lines = re.sub(r"<[^>]+>", "", value)
    else:
        raise ValueError("فرمت زیرنویس قابل پخش تشخیص داده نشد")
    if not has_persian_text(lines):
        raise ValueError("متن فارسی قابل تشخیص نبود")
    return extension, value


def write_sidecar(video: Path, extension: str, value: str) -> Path:
    destination = video.with_name(f"{video.stem}.fa{extension}")
    if not video.is_file():
        raise FileNotFoundError("فایل ویدئو دیگر در این مسیر نیست")
    # Commit only the complete file. Windows rename refuses to replace an existing destination.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", dir=video.parent,
                                     suffix=".part", delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(value)
            temporary.close()
            if os.name == "nt":
                temporary_path.rename(destination)
            else:
                os.link(temporary_path, destination)
        finally:
            temporary_path.unlink(missing_ok=True)
    return destination


def inspect_folder(root: Path, stop: Event, progress: Callable) -> list[Record]:
    ffprobe = shutil.which("ffprobe")
    files = walk_media(root, stop, progress)
    records = []
    for index, (path, sidecars) in enumerate(files, 1):
        if stop.is_set():
            break
        progress("inspect", index, len(files), path.name)
        external = [(sidecar, code) for sidecar in sidecars if (code := sidecar_language(path, sidecar)) is not None]
        embedded, error = probe_embedded(path, ffprobe)
        record = Record(parse_media(path), external, embedded, error)
        records.append(record)
        progress("record", record)
    return records


def search_and_download(records: list[Record], providers: list[Provider], stop: Event, progress: Callable) -> None:
    pending = []
    for record in records:
        record.sites.clear()
        record.download_reason = ""
        if record.has_persian:
            record.result = EXISTING
            progress("record", record)
        else:
            record.result = ""
            pending.append(record)
    try:
        for index, record in enumerate(pending, 1):
            if stop.is_set():
                break
            media = record.media
            progress("search", index, len(pending), media.path.name)
            if media.multi_episode:
                record.result = FAILED
                record.download_reason = "فایل چندقسمتی است و برای انتخاب زیرنویس به بررسی دستی نیاز دارد."
                progress("record", record)
                continue
            candidates = []
            for provider in providers:
                if stop.is_set():
                    break
                progress("site", provider.name, "در حال جست‌وجو")
                try:
                    matches = provider.search(media)
                    candidates.extend(matches)
                    status = f"{len(matches)} گزینهٔ فارسی" if matches else "گزینهٔ فارسی پیدا نشد"
                except (OSError, ValueError) as error:
                    status = f"خطا: {error}"
                record.sites[provider.name] = status
                progress("site", provider.name, status)
                progress("log", f"{provider.name}   {status}")
            if stop.is_set():
                break
            record.result, record.download_reason = download_best(record, providers, candidates, stop, progress)
            progress("record", record)
    finally:
        for record in pending:
            if not record.result:
                record.result = NOT_REVIEWED
                record.download_reason = ("دریافت به درخواست کاربر متوقف شد." if stop.is_set()
                                          else "اجرا پیش از تکمیل بررسی این فایل پایان یافت.")
                progress("record", record)


def download_best(record: Record, providers: list[Provider], candidates: list[Candidate],
                  stop: Event, progress: Callable) -> tuple[str, str]:
    suitable = [match for score, match in rank(record.media, candidates) if score >= 60]
    approximate = not suitable
    if approximate:
        suitable = [match for score, match in rank(record.media, candidates, approximate=True) if score >= 0]
    failures = [f"{name} — {status}" for name, status in record.sites.items() if status.startswith("خطا:")]
    if not suitable:
        if candidates:
            match_type = "نسخه یا شمارهٔ قسمت" if record.media.episode is not None else "نسخهٔ ویدئو"
            reason = f"گزینهٔ فارسی پیدا شد، اما تطابق {match_type} تأیید نشد."
        elif failures:
            reason = "جست‌وجو به‌علت خطای منابع کامل نشد."
        else:
            reason = "هیچ‌یک از سه سایت گزینهٔ فارسی برنگرداند."
        return FAILED, "\n".join([reason, *failures])
    provider_by_name = {provider.name: provider for provider in providers}
    attempts = Counter()
    for match in suitable:
        if stop.is_set():
            return NOT_REVIEWED, "دریافت به درخواست کاربر متوقف شد."
        if attempts[match.provider] >= 3:
            continue
        attempts[match.provider] += 1
        progress("download", match.provider, record.media.path.name)
        try:
            data = provider_by_name[match.provider].download(match)
        except (OSError, ValueError) as error:
            failure = f"{match.provider} — خطای دریافت فایل — {error}"
        else:
            try:
                extension, contents = subtitle_payload(data, record.media, match, approximate=approximate)
            except (OSError, ValueError, zipfile.BadZipFile) as error:
                failure = f"{match.provider} — اعتبارسنجی فایل — {error}"
            else:
                break
        failures.append(failure)
        progress("log", failure)
    else:
        summary = "گزینهٔ مناسب پیدا شد، اما دریافت یا اعتبارسنجی فایل موفق نبود."
        return FAILED, "\n".join([summary, *dict.fromkeys(failures)])

    if stop.is_set():
        return NOT_REVIEWED, "دریافت به درخواست کاربر متوقف شد."
    try:
        path = write_sidecar(record.media.path, extension, contents)
    except FileExistsError:
        record.external.append((record.media.path.with_name(f"{record.media.path.stem}.fa{extension}"), "fa"))
        return EXISTING, "فایل فارسی هنگام ذخیره از قبل کنار ویدئو وجود داشت."
    except OSError as error:
        reason = f"ذخیرهٔ فایل کنار ویدئو ممکن نبود — {error}"
        progress("log", reason)
        return FAILED, reason
    record.external.append((path, "fa"))
    record.downloaded = path
    record.source = match.provider
    record.approximate_release = approximate
    note = f"   {APPROXIMATE_RELEASE}" if approximate else ""
    progress("log", f"ذخیره شد   {path.name}{note}")
    return DOWNLOADED, ""
