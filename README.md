# Music Dedupe & Rename Script

This script scans a music library (organized in singer-name folders), detects duplicate tracks, and renames files to make duplicates easy to remove. It can also prefix filenames with singer/title info when missing.

## What it does

- Recursively finds `*.mp3` under a root folder.
- Reads `artist` and `title` tags from MP3 metadata (via `mutagen`).
- Detects duplicates using one of these modes:
  - `audio`: audio-content based signature (uses `ffmpeg` PCM hashing; requires `ffmpeg`).
  - `normalized-title`: treats `Song (Akustik Versiyon)` / `Song (Alternatif Versiyon)` as the same "song".
- Renames duplicate files by appending ` [DUPLICATE] N`.
- Renames can also add singer/title information to filenames when it looks missing.
- Uses a two-phase rename to reduce the chance of filename collisions.

## Dependencies

- Python 3.9+ (the script was written to run with Python 3)
- Python package:
  - `mutagen`
- External binary (recommended):
  - `ffmpeg` (used for robust audio duplicate detection in `audio` mode)

Install dependency:
```bash
python -m pip install mutagen
```

## Usage

### Dry-run (recommended first)

Run from anywhere and pass paths explicitly:
```powershell
python "dedupe_music.py" `
  --root "PATH\TO\MUSIC_ROOT" `
  --ffmpeg "PATH\TO\ffmpeg.exe" `
  --dup-mode normalized-title `
  --rename-mode singer-prefix-only `
  --dry-run
```

Meaning of the key options:

- `--root`: folder that contains singer folders (e.g. `Music/SingerName/...`)
- `--ffmpeg`: path to `ffmpeg.exe` (required for best results with `--dup-mode audio`)
- `--dup-mode`:
  - `audio` (audio-identical duplicates)
  - `normalized-title` (same song, ignoring `(Akustik/Alternatif Versiyon)` style descriptors)
- `--rename-mode` (how singer/title info is applied when missing):
  - `singer-title` (default): `Singer - Title`
  - `title-singer`: `Title - Singer`
  - `singer-prefix-only`: `Singer - <original filename stem>`
  - `metadata-artist`: use MP3 metadata `artist` tag
- `--dry-run`: prints planned renames, does not change files

### Apply renames

Remove `--dry-run`:
```powershell
python "dedupe_music.py" `
  --root "PATH\TO\MUSIC_ROOT" `
  --ffmpeg "PATH\TO\ffmpeg.exe" `
  --dup-mode normalized-title `
  --rename-mode singer-prefix-only
```

## Notes / Safety

- The script renames files in-place and does not move or delete folders.
- Always start with `--dry-run` on a small subset first (one singer folder), then run on the full library.
- Duplicate detection depends on how your files are encoded:
  - Use `--dup-mode audio` for true audio-identical duplicates.
  - Use `--dup-mode normalized-title` if you want to treat "same song, different version wording" as duplicates.

## Help

```powershell
python "dedupe_music.py" --help
```

