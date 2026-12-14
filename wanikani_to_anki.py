#!/usr/bin/env python3
"""Build an Anki deck (.apkg) that mirrors WaniKani subject pages, using the official
WaniKani API and your own API token.

Setup:
    pip install requests genanki
    export WANIKANI_TOKEN=your-v2-token   # wanikani.com > Settings > API Tokens

Usage:
    python wanikani_to_anki.py                       # everything, with audio
    python wanikani_to_anki.py --levels 1-10         # only levels 1..10
    python wanikani_to_anki.py --types kanji         # kanji only
    python wanikani_to_anki.py --no-audio            # skip audio download
    python wanikani_to_anki.py --no-study-materials  # skip your WK synonyms/notes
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

API = "https://api.wanikani.com/v2"
HEADERS = {"Wanikani-Revision": "20170710"}

TYPE_MAP = {
    "radical": ["radical"],
    "kanji": ["kanji"],
    "vocabulary": ["vocabulary", "kana_vocabulary"],
}
TYPE_ORDER = {"radical": 0, "kanji": 1, "vocabulary": 2, "kana_vocabulary": 2}

# One Anki field per piece of data, so the template (not the data) decides layout.
FIELDS = [
    "Characters", "Type", "Level", "WKLink",
    # meaning
    "MeaningPrimary", "MeaningAlternatives", "MeaningWhitelist", "MeaningBlacklist",
    "PartsOfSpeech", "MeaningMnemonic", "MeaningHint",
    # reading
    "Readings", "Onyomi", "Kunyomi", "Nanori", "ReadingMnemonic", "ReadingHint",
    "AudioFemale", "AudioMale", "UseMaleAudio", "AudioFemaleInfo", "AudioMaleInfo",
    # context
    "Sentences",
    # relationships (HTML tiles)
    "RadicalComposition", "KanjiComposition", "FoundInKanji", "FoundInVocabulary",
    "SimilarKanji",
    # your own WaniKani study materials (empty if you have none)
    "UserSynonyms", "MeaningNote", "ReadingNote",
]

CSS = """
.card { font-family: "Hiragino Sans", "Noto Sans JP", "Noto Sans", sans-serif;
        font-size: 18px; text-align: left; color: #333; background: #f5f5f5;
        max-width: 760px; margin: 0 auto; padding: 8px; }

/* front */
.front { color: #fff; padding: 36px 12px; border-radius: 8px; text-align: center; }
.front.radical { background: #00a1f1; }
.front.kanji { background: #f100a1; }
.front.vocabulary, .front.kana_vocabulary { background: #a100f1; }
.big { font-size: 72px; line-height: 1.2; }
.rimg { height: 1em; vertical-align: middle; filter: brightness(0) invert(1); }

/* back */
.level { display: none; }          /* kept in the note, not displayed (remove to show) */
.titlebar { display: flex; align-items: center; margin: 8px 0 20px; }
.titlebar .badge { font-size: 40px; }
.title { font-size: 40px; margin-left: 14px; }
.badge { display: inline-block; color: #fff; border-radius: 8px; padding: 2px 10px;
         line-height: 1.3; }
.badge.radical { background: #00a1f1; }
.badge.kanji { background: #f100a1; }
.badge.vocabulary, .badge.kana_vocabulary { background: #a100f1; }

h2 { font-size: 26px; font-weight: normal; border-bottom: 1px solid #ccc;
     padding-bottom: 4px; margin: 28px 0 12px; }
.row { margin: 8px 0; }
.lbl { color: #6b7280; margin-right: 10px; }
.lbl.strong { font-weight: bold; }
.mnem { margin: 4px 0 14px; line-height: 1.55; }
.sent div { margin-bottom: 12px; }
.sub { color: #666; font-size: 14px; }
.reading-sec.radical { display: none; }

/* readings: primary / accepted / not quizzed */
.primary { font-weight: bold; font-size: 1.25em; color: #000; }
.accepted { font-weight: normal; color: #444; }
.ignored { font-weight: normal; color: #aaa; }
.voice { font-size: 13px; color: #555; text-transform: uppercase; margin-left: 6px; }

/* highlights inside mnemonics */
.hl-radical, .hl-kanji, .hl-vocabulary, .hl-reading, .hl-ja
    { padding: 1px 5px; border-radius: 4px; }
.hl-radical { background: rgba(0,161,241,.15); color: #0077b3; }
.hl-kanji { background: rgba(241,0,161,.12); color: #b30077; }
.hl-vocabulary { background: rgba(161,0,241,.12); color: #7a00b3; }
.hl-reading, .hl-ja { background: rgba(0,0,0,.08); color: #333; }

/* composition / found-in tiles */
.tiles { display: flex; flex-wrap: wrap; }
.tile { display: inline-flex; flex-direction: column; align-items: center;
        background: #fff; border: 1px solid #ddd; border-radius: 8px;
        padding: 8px 10px; margin: 4px 8px 4px 0; min-width: 64px; }
.tile .badge { font-size: 28px; margin-bottom: 4px; }
.t-read { font-size: 14px; color: #222; }
.t-mean { font-size: 13px; color: #6b7280; }
"""

FRONT = '<div class="front {{Type}}"><div class="big">{{Characters}}</div></div>'

BACK = """
<div class="level">Level {{Level}}</div>
<div class="titlebar">
  <span class="badge {{Type}}">{{Characters}}</span>
  <span class="title">{{MeaningPrimary}}</span>
</div>

<h2>Meaning</h2>
<div class="row"><span class="lbl strong">Primary</span><b>{{MeaningPrimary}}</b></div>
{{#MeaningAlternatives}}<div class="row"><span class="lbl">Alternative</span>{{MeaningAlternatives}}</div>{{/MeaningAlternatives}}
{{#UserSynonyms}}<div class="row"><span class="lbl">User Synonyms</span>{{UserSynonyms}}</div>{{/UserSynonyms}}
{{#PartsOfSpeech}}<div class="row"><span class="lbl">Word Type</span>{{PartsOfSpeech}}</div>{{/PartsOfSpeech}}
<div class="lbl">Explanation</div>
<div class="mnem">{{MeaningMnemonic}}</div>
{{#MeaningHint}}<div class="lbl">Hint</div><div class="mnem">{{MeaningHint}}</div>{{/MeaningHint}}
{{#MeaningNote}}<div class="lbl">Note</div><div class="mnem">{{MeaningNote}}</div>{{/MeaningNote}}

<div class="reading-sec {{Type}}">
<h2>Reading</h2>
{{#Readings}}<div class="row">{{Readings}}</div>{{/Readings}}
{{#Onyomi}}<div class="row"><span class="lbl">On'yomi</span>{{Onyomi}}</div>{{/Onyomi}}
{{#Kunyomi}}<div class="row"><span class="lbl">Kun'yomi</span>{{Kunyomi}}</div>{{/Kunyomi}}
{{#Nanori}}<div class="row"><span class="lbl">Nanori</span>{{Nanori}}</div>{{/Nanori}}
<div class="row">
{{#UseMaleAudio}}{{AudioMale}}<span class="voice">{{AudioMaleInfo}}</span>{{/UseMaleAudio}}
{{^UseMaleAudio}}{{AudioFemale}}<span class="voice">{{AudioFemaleInfo}}</span>{{/UseMaleAudio}}
</div>
{{#ReadingMnemonic}}<div class="lbl">Explanation</div><div class="mnem">{{ReadingMnemonic}}</div>{{/ReadingMnemonic}}
{{#ReadingHint}}<div class="lbl">Hint</div><div class="mnem">{{ReadingHint}}</div>{{/ReadingHint}}
{{#ReadingNote}}<div class="lbl">Note</div><div class="mnem">{{ReadingNote}}</div>{{/ReadingNote}}
</div>

{{#Sentences}}<h2>Context</h2>
<div class="lbl">Context Sentences</div>
<div class="sent">{{Sentences}}</div>{{/Sentences}}

{{#RadicalComposition}}<h2>Radical Composition</h2><div class="tiles">{{RadicalComposition}}</div>{{/RadicalComposition}}
{{#KanjiComposition}}<h2>Kanji Composition</h2><div class="tiles">{{KanjiComposition}}</div>{{/KanjiComposition}}
{{#FoundInKanji}}<h2>Found in Kanji</h2><div class="tiles">{{FoundInKanji}}</div>{{/FoundInKanji}}
{{#FoundInVocabulary}}<h2>Found in Vocabulary</h2><div class="tiles">{{FoundInVocabulary}}</div>{{/FoundInVocabulary}}
{{#SimilarKanji}}<h2>Visually Similar Kanji</h2><div class="tiles">{{SimilarKanji}}</div>{{/SimilarKanji}}
{{#WKLink}}<div class="sub" style="margin-top:24px"><a href="{{WKLink}}">WaniKani page</a></div>{{/WKLink}}
"""

MODEL = genanki.Model(
    1607392324,
    "WaniKani replica",
    fields=[{"name": n} for n in FIELDS],
    templates=[{"name": "Card", "qfmt": FRONT, "afmt": BACK}],
    css=CSS,
)

FAILURES = []      # (label, reason, url) for every download that gave up
MEDIA = set()      # media files that must be packaged
RADICAL_IMG = {}   # subject id -> filename, for radicals that are only an image


# ----------------------------------------------------------------------------- API

def fetch_all(token, endpoint, params=None):
    url, out = f"{API}/{endpoint}", []
    headers = {**HEADERS, "Authorization": f"Bearer {token}"}
    first = True
    while url:
        for attempt in range(4):
            r = requests.get(url, headers=headers, params=params if first else None,
                             timeout=30)
            if r.status_code != 429:
                break
            time.sleep(15 * (attempt + 1))  # WaniKani allows 60 requests/minute
        r.raise_for_status()
        first = False
        body = r.json()
        out.extend(body["data"])
        url = body["pages"]["next_url"]
        print(f"{endpoint}: fetched {len(out)}/{body['total_count']}")
    return out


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


# ------------------------------------------------------------------ small formatters

def clean(text):
    """Turn WaniKani's <radical>/<kanji>/... markup into styled spans."""
    if not text:
        return ""
    text = re.sub(r"<(/?)(radical|kanji|vocabulary|reading|ja)>",
                  lambda m: "</span>" if m.group(1) else f'<span class="hl-{m.group(2)}">',
                  text)
    return text.replace("\r\n", "\n").replace("\n", "<br>")


def esc_join(items, sep=", "):
    return sep.join(html.escape(i) for i in items)


def plain(text):
    """User-written text: escape it, keep line breaks."""
    return html.escape(text).replace("\r\n", "\n").replace("\n", "<br>") if text else ""


def primary_meaning(d):
    ms = d["meanings"]
    return next((m["meaning"] for m in ms if m["primary"]), ms[0]["meaning"] if ms else "")


def primary_reading(d):
    rs = d.get("readings") or []
    return next((r["reading"] for r in rs if r["primary"]), rs[0]["reading"] if rs else "")


def chars_html(s):
    d = s["data"]
    if d.get("characters"):
        return html.escape(d["characters"])
    fname = RADICAL_IMG.get(s["id"])
    if fname:
        return f'<img class="rimg" src="{fname}">'
    return html.escape(d["slug"])  # no image could be fetched


def tile(s):
    d = s["data"]
    reading = primary_reading(d)
    return ('<span class="tile"><span class="badge {t}">{c}</span>{r}'
            '<span class="t-mean">{m}</span></span>').format(
        t=s["object"], c=chars_html(s),
        r=f'<span class="t-read">{html.escape(reading)}</span>' if reading else "",
        m=html.escape(primary_meaning(d)))


def tiles(ids, by_id, keep_order=False):
    subs = [by_id[i] for i in ids if i in by_id]
    if not keep_order:
        subs.sort(key=lambda s: (s["data"]["level"], s["data"]["lesson_position"]))
    return "".join(tile(s) for s in subs)


def fmt_readings(rs):
    # primary = the reading WaniKani emphasizes; accepted = also quizzed;
    # anything else (e.g. nanori) is shown dimmed.
    rs = sorted(rs, key=lambda r: (not r["primary"], not r.get("accepted_answer", True)))
    return ", ".join(
        '<span class="{}">{}</span>'.format(
            "primary" if r["primary"]
            else "accepted" if r.get("accepted_answer", True) else "ignored",
            html.escape(r["reading"]))
        for r in rs)


# ---------------------------------------------------------------------- radical images

def prefetch_radical_images(by_id, media_dir):
    """Radicals with no character are images. Download them once, up front, since
    they're shown on the radical's own card and in every kanji tile that uses them."""
    for s in by_id.values():
        d = s["data"]
        if s["object"] != "radical" or d.get("characters"):
            continue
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
                MEDIA.add(path)
                RADICAL_IMG[s["id"]] = fname
                break
        else:
            print(f"no image available ({len(imgs)} tried): {label}", file=sys.stderr)
            FAILURES.append((label, f"all {len(imgs)} images failed", ""))


# --------------------------------------------------------------------------- notes

def to_note(s, ctx):
    d, kind, by_id = s["data"], s["object"], ctx["by_id"]
    v = {
        "Characters": chars_html(s), "Type": kind, "Level": str(d["level"]),
        "WKLink": d.get("document_url") or "",
    }

    # meaning
    alts = [m["meaning"] for m in d["meanings"] if not m["primary"]]
    aux = d.get("auxiliary_meanings") or []
    v["MeaningPrimary"] = html.escape(primary_meaning(d))
    v["MeaningAlternatives"] = esc_join(alts)
    v["MeaningWhitelist"] = esc_join(a["meaning"] for a in aux if a["type"] == "whitelist")
    v["MeaningBlacklist"] = esc_join(a["meaning"] for a in aux if a["type"] == "blacklist")
    v["PartsOfSpeech"] = esc_join(p.replace("_", " ") for p in d.get("parts_of_speech") or [])
    v["MeaningMnemonic"] = clean(d.get("meaning_mnemonic"))
    v["MeaningHint"] = clean(d.get("meaning_hint"))

    # reading
    rs = d.get("readings") or []
    if kind == "kanji":
        for field, t in (("Onyomi", "onyomi"), ("Kunyomi", "kunyomi"), ("Nanori", "nanori")):
            v[field] = fmt_readings([r for r in rs if r.get("type") == t])
    elif rs:
        v["Readings"] = fmt_readings(rs)
    v["ReadingMnemonic"] = clean(d.get("reading_mnemonic"))
    v["ReadingHint"] = clean(d.get("reading_hint"))

    # audio: one female + one male recording; UseMaleAudio picks which one the card shows
    audio = {"female": "", "male": ""}
    info = {"female": "", "male": ""}
    if ctx["audio"] and d.get("pronunciation_audios"):
        auds = [a for a in d["pronunciation_audios"] if a["content_type"] == "audio/mpeg"]
        # If a word has several readings, prefer recordings of the primary one.
        primary = next((r["reading"] for r in rs if r["primary"]), None)
        auds = [a for a in auds if a["metadata"].get("pronunciation") == primary] or auds
        for gender in audio:
            a = next((a for a in auds if a["metadata"].get("gender") == gender), None)
            if not a:
                continue
            fname = f"wk_{s['id']}_{gender[0]}.mp3"
            path = os.path.join(ctx["media_dir"], fname)
            if download(a["url"], path, f"{d.get('characters')} (id {s['id']}) {gender} audio"):
                MEDIA.add(path)
                audio[gender] = f"[sound:{fname}]"
                m = a["metadata"]
                who = m.get("voice_actor_name") or ""
                desc = m.get("voice_description") or ""
                info[gender] = html.escape(
                    f"{who} ({desc}, {gender})" if who else f"({desc}, {gender})")
    # Flag is non-empty -> card uses the male voice. With both voices present it is
    # a coin flip (seeded by subject id so rebuilds keep the same voice); with only
    # one voice present the flag is set to match whichever exists.
    if audio["male"] and audio["female"]:
        use_male = "1" if random.Random(s["id"]).random() < 0.5 else ""
    else:
        use_male = "1" if audio["male"] else ""
    v.update(AudioFemale=audio["female"], AudioMale=audio["male"], UseMaleAudio=use_male,
             AudioFemaleInfo=info["female"], AudioMaleInfo=info["male"])

    # context sentences
    v["Sentences"] = "".join(
        f'<div>{html.escape(c["ja"])}<br><span class="sub">{html.escape(c["en"])}</span></div>'
        for c in d.get("context_sentences") or [])

    # relationships
    comp = d.get("component_subject_ids") or []
    amal = d.get("amalgamation_subject_ids") or []
    if kind == "kanji":
        v["RadicalComposition"] = tiles(comp, by_id, keep_order=True)
        v["FoundInVocabulary"] = tiles(amal, by_id)
        v["SimilarKanji"] = tiles(d.get("visually_similar_subject_ids") or [], by_id)
    elif kind == "radical":
        v["FoundInKanji"] = tiles(amal, by_id)
    else:
        v["KanjiComposition"] = tiles(comp, by_id, keep_order=True)

    # your own study materials
    st = ctx["study"].get(s["id"])
    if st:
        v["UserSynonyms"] = esc_join(st.get("meaning_synonyms") or [])
        v["MeaningNote"] = plain(st.get("meaning_note"))
        v["ReadingNote"] = plain(st.get("reading_note"))

    return genanki.Note(model=MODEL, fields=[v.get(n, "") for n in FIELDS],
                        guid=f"wk-{s['id']}", tags=[f"WK_level_{d['level']}", kind])


def safe_note(s, ctx):
    """One odd record must not kill a run that has already downloaded thousands of files."""
    try:
        return to_note(s, ctx)
    except Exception as e:  # noqa: BLE001
        label = f"{s['object']} id {s['id']} ({s['data'].get('slug')})"
        print(f"could not build {label}: {type(e).__name__}: {e}", file=sys.stderr)
        FAILURES.append((label, f"build error: {type(e).__name__}: {e}", ""))
        return None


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
    ap.add_argument("--no-study-materials", dest="study", action="store_false",
                    help="skip fetching your own WaniKani synonyms and notes")
    ap.add_argument("--out", default="wanikani.apkg")
    args = ap.parse_args()

    token = os.environ.get("WANIKANI_TOKEN")
    if not token:
        sys.exit("Set WANIKANI_TOKEN first.")

    # Always fetch every subject: composition tiles need to look up radicals/kanji/vocab
    # that may sit outside the --types/--levels you asked for.
    everything = fetch_all(token, "subjects")
    by_id = {s["id"]: s for s in everything if not s["data"].get("hidden_at")}
    kinds = {t for k in args.types.split(",") for t in TYPE_MAP[k.strip()]}
    levels = parse_levels(args.levels)
    subjects = [s for s in by_id.values()
                if s["object"] in kinds and (not levels or s["data"]["level"] in levels)]
    # Level by level, in WaniKani's teaching order: radicals, then kanji, then vocab.
    subjects.sort(key=lambda s: (s["data"]["level"], TYPE_ORDER[s["object"]],
                                 s["data"]["lesson_position"]))

    study = {}
    if args.study:
        try:
            for m in fetch_all(token, "study_materials"):
                study[m["data"]["subject_id"]] = m["data"]
        except Exception as e:  # noqa: BLE001
            print(f"study materials skipped: {type(e).__name__}: {e}", file=sys.stderr)

    os.makedirs("wk_media", exist_ok=True)
    prefetch_radical_images(by_id, "wk_media")
    ctx = {"by_id": by_id, "study": study, "audio": args.audio, "media_dir": "wk_media"}

    deck = genanki.Deck(2059400110, "WaniKani (personal)")
    # Audio downloads dominate the runtime, so build notes in parallel (order kept).
    built = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        for i, note in enumerate(ex.map(lambda s: safe_note(s, ctx), subjects), 1):
            if note:
                deck.add_note(note)
                built += 1
            if i % 250 == 0 or i == len(subjects):
                print(f"built {i}/{len(subjects)}")

    if FAILURES:
        with open("wk_audio_failures.txt", "w", encoding="utf-8") as f:
            for label, reason, url in FAILURES:
                f.write(f"{reason}\t{label}\t{url}\n")
        print(f"{len(FAILURES)} problems; see wk_audio_failures.txt. "
              f"Rerun the script to retry downloads (finished files are cached).")

    pkg = genanki.Package(deck)
    pkg.media_files = sorted(MEDIA)
    pkg.write_to_file(args.out)
    levels_seen = sorted({s["data"]["level"] for s in subjects})
    print(f"Wrote {args.out}: {built} notes, levels {levels_seen[:1]}..{levels_seen[-1:]}")


if __name__ == "__main__":
    main()
