#!/usr/bin/env python3
"""Build an Anki deck (.apkg) from the WaniKani API using your own API token.

Setup:
    pip install requests genanki
    export WANIKANI_TOKEN=your-v2-token   # wanikani.com > Settings > API Tokens

Usage:
    python wanikani_to_anki.py                      # radicals + kanji + vocab, with audio
    python wanikani_to_anki.py --levels 1-10        # only levels 1..10
    python wanikani_to_anki.py --types kanji        # kanji only
    python wanikani_to_anki.py --no-audio           # skip audio download
"""
import argparse
import html
import os
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import genanki
import requests

API = "https://api.wanikani.com/v2/subjects"
HEADERS = {"Wanikani-Revision": "20170710"}

TYPE_MAP = {
    "radical": ["radical"],
    "kanji": ["kanji"],
    "vocabulary": ["vocabulary", "kana_vocabulary"],
}

CSS = """
.card { font-family: "Hiragino Sans", "Noto Sans JP", sans-serif; font-size: 20px;
        text-align: center; color: #222; background: #fafafa; }
.front { color: #fff; padding: 36px 12px; border-radius: 8px; margin-bottom: 8px; }
.front.radical { background: #00a1f1; }
.front.kanji { background: #f100a1; }
.front.vocabulary, .front.kana_vocabulary { background: #a100f1; }
.big { font-size: 72px; margin: 0; }
.sub { color: #666; font-size: 14px; }
.primary { font-weight: bold; color: #000; }
.accepted { font-weight: normal; color: #444; }
.ignored { font-weight: normal; color: #aaa; }
.mnem { text-align: left; font-size: 16px; margin: 12px auto; max-width: 640px; }
.radical { background: #00a1f1; color: #fff; padding: 0 4px; border-radius: 3px; }
.kanji { background: #f100a1; color: #fff; padding: 0 4px; border-radius: 3px; }
.vocabulary { background: #a100f1; color: #fff; padding: 0 4px; border-radius: 3px; }
.reading, .ja { background: #555; color: #fff; padding: 0 4px; border-radius: 3px; }
.sent { text-align: left; font-size: 16px; margin: 8px auto; max-width: 640px; }
"""

MODEL = genanki.Model(
    1607392323,
    "WaniKani-style",
    fields=[
        {"name": "Characters"}, {"name": "Type"}, {"name": "Level"},
        {"name": "Meanings"}, {"name": "Readings"},
        {"name": "Onyomi"}, {"name": "Kunyomi"}, {"name": "Nanori"},
        {"name": "MeaningMnemonic"}, {"name": "ReadingMnemonic"},
        {"name": "PartsOfSpeech"}, {"name": "Sentences"},
        {"name": "AudioFemale"}, {"name": "AudioMale"}, {"name": "UseMaleAudio"},
    ],
    templates=[
        {
            "name": "Card",
            # Level is kept in the note but hidden from view.
            "qfmt": '<div class="front {{Type}}"><div class="big">{{Characters}}</div></div>'
                    '<div style="display:none">level {{Level}}</div>',
            "afmt": '{{FrontSide}}<hr id="answer">'
                    '<div><b>{{Meanings}}</b></div>'
                    '{{#Readings}}<div>{{Readings}}</div>{{/Readings}}'
                    '{{#Onyomi}}<div><span class="sub">On\'yomi:</span> {{Onyomi}}</div>{{/Onyomi}}'
                    '{{#Kunyomi}}<div><span class="sub">Kun\'yomi:</span> {{Kunyomi}}</div>{{/Kunyomi}}'
                    '{{#Nanori}}<div><span class="sub">Nanori:</span> {{Nanori}}</div>{{/Nanori}}'
                    # UseMaleAudio non-empty -> male voice, empty -> female voice.
                    '{{#UseMaleAudio}}{{AudioMale}}{{/UseMaleAudio}}'
                    '{{^UseMaleAudio}}{{AudioFemale}}{{/UseMaleAudio}}'
                    '<div class="sub">{{PartsOfSpeech}}</div>'
                    '<div class="mnem">{{MeaningMnemonic}}</div>'
                    '{{#ReadingMnemonic}}<div class="mnem">{{ReadingMnemonic}}</div>{{/ReadingMnemonic}}'
                    '<div class="sent">{{Sentences}}</div>',
        },
    ],
    css=CSS,
)


def clean(text):
    """Turn WaniKani's <radical>/<kanji>/... markup into styled spans."""
    if not text:
        return ""
    text = re.sub(r"<(/?)(radical|kanji|vocabulary|reading|ja)>",
                  lambda m: "</span>" if m.group(1) else f'<span class="{m.group(2)}">',
                  text)
    return text.replace("\n", "<br>")


def fetch_subjects(token, types, levels):
    params = {"types": ",".join(types)}
    if levels:
        params["levels"] = ",".join(str(l) for l in levels)
    url, out = API, []
    headers = {**HEADERS, "Authorization": f"Bearer {token}"}
    while url:
        r = requests.get(url, headers=headers, params=params if url == API else None,
                         timeout=30)
        if r.status_code == 429:
            print("Rate limited; wait a minute and rerun.", file=sys.stderr)
            sys.exit(1)
        r.raise_for_status()
        body = r.json()
        out.extend(body["data"])
        url = body["pages"]["next_url"]
        print(f"fetched {len(out)}/{body['total_count']}")
    return out


FAILURES = []  # (label, reason, url) for every download that gave up


def download(url, path, label="", tries=4, quiet=False):
    """Download to path (atomically, so a crash never leaves a corrupt file)."""
    if os.path.exists(path):
        return True
    reason = ""
    for i in range(tries):
        try:
            r = requests.get(url, timeout=30)
            if r.status_code in (403, 404, 410):  # retrying won't help
                reason = f"HTTP {r.status_code}"
                break
            if r.status_code == 429 or r.status_code >= 500:
                reason = f"HTTP {r.status_code}"
                try:
                    wait = float(r.headers.get("Retry-After", 5 * (i + 1)))
                except ValueError:
                    wait = 5 * (i + 1)
                time.sleep(wait)
                continue
            r.raise_for_status()
            with open(path + ".part", "wb") as f:
                f.write(r.content)
            os.replace(path + ".part", path)
            return True
        except requests.RequestException as e:
            reason = type(e).__name__
            time.sleep(2 * (i + 1))
    if not quiet:
        print(f"download failed ({reason}): {label} {url}", file=sys.stderr)
        FAILURES.append((label, reason, url))
    return False


def to_note(s, media_dir, media_files, download_audio):
    d = s["data"]
    chars = html.escape(d["characters"]) if d.get("characters") else ""
    if not chars:
        # Image-only radicals: try every PNG (256px first), then the SVG, and recolor
        # to white for the colored front. A file already sitting in wk_media/ as
        # wk_<id>.png (or .svg) is used as-is, so images can also be added by hand.
        imgs = [i for i in d.get("character_images", [])
                if i["content_type"] in ("image/png", "image/svg+xml")]
        imgs.sort(key=lambda i: (i["content_type"] != "image/png",
                                 not i["metadata"].get("dimensions", "").startswith("256")))
        label = f"radical {d['slug']} (id {s['id']}) image"
        for img in imgs:
            ext = "png" if img["content_type"] == "image/png" else "svg"
            fname = f"wk_{s['id']}.{ext}"
            path = os.path.join(media_dir, fname)
            if download(img["url"], path, label, quiet=True):
                media_files.append(path)
                chars = (f'<img src="{fname}" style="height:72px;'
                         f'filter:brightness(0) invert(1)">')
                break
        if not chars:
            print(f"no image available ({len(imgs)} tried): {label}", file=sys.stderr)
            FAILURES.append((label, f"all {len(imgs)} images failed", ""))
            chars = html.escape(d["slug"])
    meanings = ", ".join(
        html.escape(m["meaning"])
        for m in sorted(d["meanings"], key=lambda m: not m["primary"]))
    def fmt(rs):
        # primary = the reading WaniKani emphasizes; accepted = also quizzed;
        # anything else (e.g. nanori) is shown dimmed.
        rs = sorted(rs, key=lambda r: (not r["primary"], not r.get("accepted_answer", True)))
        return ", ".join(
            '<span class="{}">{}</span>'.format(
                "primary" if r["primary"]
                else "accepted" if r.get("accepted_answer", True) else "ignored",
                html.escape(r["reading"]))
            for r in rs)

    readings = onyomi = kunyomi = nanori = ""
    rs = d.get("readings") or []
    if s["object"] == "kanji":
        by_type = lambda t: fmt([r for r in rs if r.get("type") == t])
        onyomi, kunyomi, nanori = by_type("onyomi"), by_type("kunyomi"), by_type("nanori")
    elif rs:
        readings = fmt(rs)
    sentences = "".join(
        f'<div>{html.escape(c["ja"])}<br><span class="sub">{html.escape(c["en"])}</span></div>'
        for c in d.get("context_sentences", []))
    audio = {"female": "", "male": ""}
    if download_audio and d.get("pronunciation_audios"):
        auds = [a for a in d["pronunciation_audios"] if a["content_type"] == "audio/mpeg"]
        # If a word has several readings, prefer recordings of the primary one.
        primary = next((r["reading"] for r in rs if r["primary"]), None)
        auds = [a for a in auds if a["metadata"].get("pronunciation") == primary] or auds
        for gender in audio:
            a = next((a for a in auds if a["metadata"].get("gender") == gender), None)
            if not a:
                continue
            fname = f"wk_{s['id']}_{gender[0]}.mp3"
            path = os.path.join(media_dir, fname)
            if download(a["url"], path,
                        f"{d.get('characters')} (id {s['id']}) {gender} audio"):
                media_files.append(path)
                audio[gender] = f"[sound:{fname}]"
    # Flag is non-empty -> card uses the male voice. With both voices present it is
    # a coin flip (seeded by subject id so rebuilds keep the same voice); with only
    # one voice present the flag is set to match whichever exists.
    if audio["male"] and audio["female"]:
        use_male = "1" if random.Random(s["id"]).random() < 0.5 else ""
    else:
        use_male = "1" if audio["male"] else ""
    fields = [
        chars, s["object"], str(d["level"]), meanings, readings,
        onyomi, kunyomi, nanori,
        clean(d.get("meaning_mnemonic")), clean(d.get("reading_mnemonic")),
        ", ".join(d.get("parts_of_speech", [])), sentences,
        audio["female"], audio["male"], use_male,
    ]
    return genanki.Note(model=MODEL, fields=fields, guid=f"wk-{s['id']}",
                        tags=[f"WK_level_{d['level']}", s["object"]])


def parse_levels(spec):
    if not spec:
        return None
    levels = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            levels.extend(range(int(a), int(b) + 1))
        else:
            levels.append(int(part))
    return levels


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--types", default="radical,kanji,vocabulary")
    ap.add_argument("--levels", default="")
    ap.add_argument("--no-audio", dest="audio", action="store_false",
                    help="skip downloading vocab audio")
    ap.add_argument("--out", default="wanikani.apkg")
    args = ap.parse_args()

    token = os.environ.get("WANIKANI_TOKEN")
    if not token:
        sys.exit("Set WANIKANI_TOKEN first.")

    api_types = [t for k in args.types.split(",") for t in TYPE_MAP[k.strip()]]
    subjects = fetch_subjects(token, api_types, parse_levels(args.levels))
    subjects = [s for s in subjects if not s["data"].get("hidden_at")]
    # Level by level, in WaniKani's teaching order: radicals, then kanji, then vocab.
    order = {"radical": 0, "kanji": 1, "vocabulary": 2, "kana_vocabulary": 2}
    subjects.sort(key=lambda s: (s["data"]["level"], order[s["object"]],
                                 s["data"]["lesson_position"]))

    os.makedirs("wk_media", exist_ok=True)
    media_files = []
    deck = genanki.Deck(2059400110, "WaniKani (personal)")
    # Audio downloads dominate the runtime, so build notes in parallel (order kept).
    with ThreadPoolExecutor(max_workers=4) as ex:
        notes = ex.map(lambda s: to_note(s, "wk_media", media_files, args.audio), subjects)
        for i, note in enumerate(notes, 1):
            deck.add_note(note)
            if i % 250 == 0 or i == len(subjects):
                print(f"built {i}/{len(subjects)}")

    if FAILURES:
        with open("wk_audio_failures.txt", "w", encoding="utf-8") as f:
            for label, reason, url in FAILURES:
                f.write(f"{reason}\t{label}\t{url}\n")
        print(f"{len(FAILURES)} downloads failed; see wk_audio_failures.txt. "
              f"Rerun the script to retry just those (finished files are cached).")

    pkg = genanki.Package(deck)
    pkg.media_files = media_files
    pkg.write_to_file(args.out)
    levels = sorted({s["data"]["level"] for s in subjects})
    print(f"Wrote {args.out}: {len(subjects)} subjects, levels {levels[:1]}..{levels[-1:]}")


if __name__ == "__main__":
    main()
