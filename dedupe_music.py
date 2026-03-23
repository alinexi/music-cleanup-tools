import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Avoid Windows console UnicodeEncodeError (e.g. Turkish dotless 'ı').
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


INVALID_FILENAME_CHARS = set('<>:"/\\|?*')


def safe_filename(s: str) -> str:
    s = s.strip()
    if not s:
        return "Unknown Artist"
    return "".join("_" if c in INVALID_FILENAME_CHARS else c for c in s)


def normalize_artist(s: str) -> str:
    # Keep it readable, but normalize whitespace.
    return " ".join(s.split()).strip()


def normalize_title_for_duplicates(title: Optional[str]) -> str:
    """
    Normalize song title for "same song" duplicate detection.
    Removes trailing descriptors like "(Akustik Versiyon)" so that:
    "Song (Akustik Versiyon)" and "Song" map to the same key.
    """
    if not title:
        return ""
    s = title.replace("_", " ").strip()
    # Remove parenthetical descriptor (common in your filenames/titles).
    if "(" in s:
        s = s.split("(", 1)[0].strip()
    s = " ".join(s.split())
    return s.lower()


def get_easy_tags_mp3(path: Path) -> Tuple[Optional[str], Optional[str]]:
    """
    Returns (artist, title) extracted from ID3.
    """
    try:
        from mutagen.easyid3 import EasyID3
        from mutagen.id3 import ID3NoHeaderError
    except Exception:
        raise RuntimeError(
            "Missing dependency `mutagen`. Install it with: pip install mutagen"
        )

    artist = None
    title = None
    try:
        tags = EasyID3(str(path))
        artist_list = tags.get("artist") or []
        title_list = tags.get("title") or []
        if artist_list:
            artist = str(artist_list[0]).strip() or None
        if title_list:
            title = str(title_list[0]).strip() or None
    except ID3NoHeaderError:
        pass
    except Exception:
        # If tags can't be parsed, keep going; duplicates will still work.
        pass
    return artist, title


def ffmpeg_pcm_sha256(path: Path, sample_rate: int = 44100, ffmpeg_exe: Optional[str] = None) -> str:
    """
    Compute SHA-256 over normalized mono PCM produced by ffmpeg.
    This is more robust than hashing the original file bytes.
    """
    if ffmpeg_exe:
        ffmpeg_resolved = Path(ffmpeg_exe).expanduser().resolve()
        if not ffmpeg_resolved.exists():
            raise RuntimeError(f"`ffmpeg` not found: {ffmpeg_resolved}")
        ffmpeg_cmd = str(ffmpeg_resolved)
    else:
        ffmpeg_cmd = "ffmpeg"
        if shutil.which(ffmpeg_cmd) is None:
            raise RuntimeError("`ffmpeg` not found in PATH. Provide --ffmpeg to point to it.")

    cmd = [
        ffmpeg_cmd,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sample_rate),
        "-f",
        "s16le",
        "-",
    ]

    p = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=1024 * 1024,
    )
    assert p.stdout is not None

    h = hashlib.sha256()
    chunk_size = 1024 * 1024
    while True:
        chunk = p.stdout.read(chunk_size)
        if not chunk:
            break
        h.update(chunk)

    rc = p.wait()
    if rc != 0:
        raise RuntimeError(f"ffmpeg failed on: {path}")
    return h.hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def signature_for_file(
    path: Path,
    cache: Dict[str, str],
    strategy: str,
    ffmpeg_exe: Optional[str] = None,
) -> str:
    st = path.stat()
    key = f"{path}|{st.st_mtime_ns}|{st.st_size}"
    if key in cache:
        return cache[key]

    if strategy == "ffmpeg_pcm":
        sig = ffmpeg_pcm_sha256(path, ffmpeg_exe=ffmpeg_exe)
    elif strategy == "file_sha256":
        sig = file_sha256(path)
    else:
        raise ValueError(f"Unknown signature strategy: {strategy}")

    cache[key] = sig
    return sig


@dataclass
class Track:
    path: Path
    artist: Optional[str]
    singer: Optional[str]
    title: Optional[str]
    signature: str
    duplicate_rank: Optional[int] = None  # 1 means canonical, 2..N means duplicates

    def stem(self) -> str:
        return self.path.stem


def plan_renames(
    tracks: List[Track],
    duplicate_suffix: str,
    rename_mode: str,
) -> Dict[Path, Path]:
    """
    Returns mapping old_path -> new_path
    """
    plan: Dict[Path, Path] = {}
    for t in tracks:
        old = t.path
        base = old.stem
        ext = old.suffix  # includes leading dot

        base_lower = base.lower()
        base_for_match = base_lower.replace("_", " ").replace("-", " ").replace(".", " ")
        base_for_match = " ".join(base_for_match.split())
        new_base = base

        # 1) Prefix/format using singer + title (requested behavior).
        singer = (normalize_artist(t.singer) if t.singer else None)
        title = (t.title.strip() if t.title else None)

        singer_clean = safe_filename(singer) if singer else None
        title_clean = safe_filename(normalize_artist(title)) if title else None

        if rename_mode in {"singer-title", "title-singer", "singer-prefix-only"} and singer_clean:
            singer_lower = singer_clean.lower()
            if singer_lower not in base_for_match:
                if rename_mode == "singer-title":
                    # Use MP3 title when available to ensure "Singer - Track".
                    if title_clean:
                        new_base = f"{singer_clean} - {title_clean}"
                    else:
                        new_base = f"{singer_clean} - {new_base}"
                elif rename_mode == "title-singer":
                    # Use MP3 title when available to ensure "Track - Singer".
                    if title_clean:
                        new_base = f"{title_clean} - {singer_clean}"
                    else:
                        new_base = f"{new_base} - {singer_clean}"
                else:
                    new_base = f"{singer_clean} - {new_base}"
        elif rename_mode == "metadata-artist":
            # Fallback to metadata artist (may be long/complex).
            artist = (normalize_artist(t.artist) if t.artist else None)
            if artist:
                artist_clean = safe_filename(artist)
                artist_lower = artist_clean.lower()
                if artist_lower not in base_lower:
                    new_base = f"{artist_clean} - {new_base}"

        # 2) Mark duplicates (skip canonical)
        if t.duplicate_rank is not None and t.duplicate_rank > 1:
            new_base = f"{new_base}{duplicate_suffix} {t.duplicate_rank-1}"

        if new_base == base:
            continue

        desired = old.with_name(new_base + ext)
        desired = desired.resolve()

        # Resolve collisions deterministically by adding " (n)".
        if desired.exists() and desired.resolve() != old.resolve():
            parent = old.parent
            k = 1
            while True:
                candidate = parent / f"{new_base} ({k}){ext}"
                if not candidate.exists():
                    desired = candidate.resolve()
                    break
                k += 1

        # If the desired path is currently the "old" path of another file that will be renamed,
        # we still allow it; the apply step will use a temp phase to avoid swaps.
        plan[old.resolve()] = desired

    # Remove no-op renames
    plan = {k: v for k, v in plan.items() if k.resolve() != v.resolve()}
    return plan


def apply_renames(plan: Dict[Path, Path], dry_run: bool) -> None:
    if not plan:
        return

    if dry_run:
        for old, new in sorted(plan.items(), key=lambda x: str(x[0]).lower()):
            print(f"[DRY RUN] {old} -> {new}")
        return

    # Two-phase rename to avoid collisions/swaps.
    root = Path.cwd()
    temp_dir = root / ".dedupe_temp_rename"
    temp_dir.mkdir(parents=True, exist_ok=True)

    old_to_temp: Dict[Path, Path] = {}

    for i, (old, new) in enumerate(plan.items(), start=1):
        tmp = temp_dir / f"tmp_{i}_{old.name}"
        # If tmp exists from a previous run, ensure uniqueness.
        if tmp.exists():
            tmp = temp_dir / f"tmp_{i}_{int(time.time())}_{old.name}"
        os.replace(str(old), str(tmp))
        old_to_temp[old] = tmp

    for old, new in plan.items():
        tmp = old_to_temp[old]
        new.parent.mkdir(parents=True, exist_ok=True)
        os.replace(str(tmp), str(new))

    # Best-effort cleanup.
    try:
        shutil.rmtree(temp_dir)
    except Exception:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Detect audio duplicates and rename them.")
    parser.add_argument(
        "--root",
        default=str(Path.cwd()),
        help="Root folder containing singer-named subfolders (default: current dir).",
    )
    parser.add_argument(
        "--ext",
        default=".mp3",
        help="File extension to scan (default: .mp3).",
    )
    parser.add_argument(
        "--strategy",
        choices=["auto", "ffmpeg_pcm", "file_sha256"],
        default="auto",
        help="Signature strategy. auto uses ffmpeg when available.",
    )
    parser.add_argument(
        "--duplicate-suffix",
        default=" [DUPLICATE]",
        help="Suffix appended to duplicate filenames (default: ' [DUPLICATE]').",
    )
    parser.add_argument(
        "--cache",
        default=".dedupe_cache.json",
        help="Cache file for signatures (default: .dedupe_cache.json).",
    )
    parser.add_argument(
        "--ffmpeg",
        default=None,
        help="Path to ffmpeg.exe (optional). If provided, used for ffmpeg_pcm hashing.",
    )
    parser.add_argument(
        "--rename-mode",
        choices=["singer-title", "title-singer", "singer-prefix-only", "metadata-artist"],
        default="singer-title",
        help="How to add singer/track info to filenames missing it.",
    )
    parser.add_argument(
        "--dup-mode",
        choices=["audio", "normalized-title"],
        default="audio",
        help="Duplicate detection mode: audio-identical OR same song by normalized title.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Do not rename, only print planned changes.",
    )

    args = parser.parse_args()

    root = Path(args.root).expanduser().resolve()
    if not root.exists():
        print(f"Root folder not found: {root}", file=sys.stderr)
        return 2

    ext = args.ext.lower()
    if not ext.startswith("."):
        ext = "." + ext

    cache_path = root / args.cache
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    else:
        cache = {}

    if args.strategy == "auto":
        has_ffmpeg = False
        if args.ffmpeg:
            has_ffmpeg = Path(args.ffmpeg).expanduser().resolve().exists()
        else:
            has_ffmpeg = shutil.which("ffmpeg") is not None
        strategy = "ffmpeg_pcm" if has_ffmpeg else "file_sha256"
    else:
        strategy = args.strategy

    if strategy == "file_sha256":
        print(
            "WARNING: Using file byte hash (ffmpeg not found or strategy forced). "
            "This detects only exact-file duplicates.",
            file=sys.stderr,
        )

    print(f"Scanning: {root}")
    print(f"Files: *{ext}  Strategy: {strategy}  Dup mode: {args.dup_mode}")

    ffmpeg_exe_resolved = None
    if args.ffmpeg:
        ffmpeg_exe_resolved = str(Path(args.ffmpeg).expanduser().resolve())

    mp3_files: List[Path] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix.lower() != ext:
            continue
        mp3_files.append(p)

    if not mp3_files:
        print("No matching audio files found. Nothing to do.")
        return 0

    tracks: List[Track] = []
    for idx, p in enumerate(sorted(mp3_files, key=lambda x: str(x).lower()), start=1):
        print(f"[{idx}/{len(mp3_files)}] {p}")
        try:
            artist, title = get_easy_tags_mp3(p)
        except RuntimeError as e:
            print(str(e), file=sys.stderr)
            return 3

        # Singer comes from your folder structure:
        # - if root is a library root: first folder under root
        # - if root is already a singer folder: use root folder name
        singer = None
        try:
            rel = p.relative_to(root)
            if len(rel.parts) >= 2:
                singer = rel.parts[0]
            else:
                singer = root.name
        except Exception:
            singer = p.parent.name

        if args.dup_mode == "audio":
            sig = signature_for_file(
                p, cache=cache, strategy=strategy, ffmpeg_exe=ffmpeg_exe_resolved
            )
        else:
            base_title = normalize_title_for_duplicates(title)
            singer_key = normalize_artist(singer or "") if singer else ""
            sig = f"{singer_key}||{base_title}"

        tracks.append(Track(path=p, artist=artist, singer=singer, title=title, signature=sig))

    # Duplicate detection by signature.
    groups: Dict[str, List[Track]] = {}
    for t in tracks:
        groups.setdefault(t.signature, []).append(t)

    dup_groups = [g for g in groups.values() if len(g) > 1]
    dup_count = sum(len(g) for g in dup_groups)
    print(f"Duplicate groups: {len(dup_groups)} (files in dup groups: {dup_count})")

    # Mark canonical + duplicates.
    for g in dup_groups:
        g_sorted = sorted(g, key=lambda t: str(t.path).lower())
        for rank, t in enumerate(g_sorted, start=1):
            t.duplicate_rank = rank

    # Plan renames.
    plan = plan_renames(tracks, duplicate_suffix=args.duplicate_suffix, rename_mode=args.rename_mode)

    # Save cache before renames (so partial progress keeps results).
    try:
        cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

    if not plan:
        print("No renames planned (no duplicates found and/or no missing artist prefixes).")
        return 0

    print("\nPlanned renames:")
    apply_renames(plan, dry_run=args.dry_run)

    if args.dry_run:
        print("\nDry-run only. Re-run without `--dry-run` to apply.")
    else:
        print("\nRenames applied.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

