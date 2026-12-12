#!/usr/bin/env python3
"""Copy grammar note contents into Sentence Mining cards via AnkiConnect."""
import json
import logging
import urllib.request

ANKI_URL = "http://127.0.0.1:8765"

GRAMMAR_QUERY = 'deck:"Japanese Mining::Grammar Note Database" note:"Grammar Note"'
MINING_QUERY = 'deck:"Japanese Mining" note:"Sentence Mining"'

GRAMMAR_ID_FIELD = "id"
GRAMMAR_CONTENTS_FIELD = "contents"
MINING_ID_FIELD = "grammar-note-id"
MINING_COPY_FIELD = "grammar-note-copy"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("grammar-sync")


def invoke(action, **params):
    payload = json.dumps({"action": action, "version": 6, "params": params}).encode("utf-8")
    req = urllib.request.Request(ANKI_URL, payload)
    with urllib.request.urlopen(req) as resp:
        result = json.load(resp)
    if result.get("error"):
        raise RuntimeError(f"AnkiConnect error on {action}: {result['error']}")
    return result["result"]


def strip(value):
    return (value or "").strip()


def main():
    # Build grammar id -> (note_id, contents) lookup
    grammar_nids = invoke("findNotes", query=GRAMMAR_QUERY)
    log.info("Found %d grammar notes", len(grammar_nids))
    grammar = {}
    for info in invoke("notesInfo", notes=grammar_nids):
        fields = info["fields"]
        if GRAMMAR_ID_FIELD not in fields or GRAMMAR_CONTENTS_FIELD not in fields:
            log.warning("Grammar note %s missing '%s' or '%s' field, skipping",
                        info["noteId"], GRAMMAR_ID_FIELD, GRAMMAR_CONTENTS_FIELD)
            continue
        gid = strip(fields[GRAMMAR_ID_FIELD]["value"])
        if not gid:
            log.warning("Grammar note %s has empty id, skipping", info["noteId"])
            continue
        if gid in grammar:
            log.warning("Duplicate grammar id '%s' (notes %s and %s); using the latter",
                        gid, grammar[gid][0], info["noteId"])
        grammar[gid] = (info["noteId"], fields[GRAMMAR_CONTENTS_FIELD]["value"])

    # Iterate sentence mining cards -> unique notes (cards of one note share fields)
    card_ids = invoke("findCards", query=MINING_QUERY)
    log.info("Found %d sentence mining cards", len(card_ids))
    mining_nids = sorted({c["note"] for c in invoke("cardsInfo", cards=card_ids)})
    log.info("Covering %d unique sentence mining notes", len(mining_nids))

    updated = skipped_no_id = skipped_missing = unchanged = 0
    for info in invoke("notesInfo", notes=mining_nids):
        nid = info["noteId"]
        fields = info["fields"]
        if MINING_ID_FIELD not in fields or MINING_COPY_FIELD not in fields:
            log.warning("Note %s missing '%s' or '%s' field, skipping",
                        nid, MINING_ID_FIELD, MINING_COPY_FIELD)
            continue

        gid = strip(fields[MINING_ID_FIELD]["value"])
        if not gid:
            skipped_no_id += 1
            continue
        if gid not in grammar:
            log.info("Note %s: grammar-note-id '%s' not found in grammar notes, skipping", nid, gid)
            skipped_missing += 1
            continue

        grammar_nid, contents = grammar[gid]
        old = fields[MINING_COPY_FIELD]["value"]
        if old == contents:
            unchanged += 1
            continue

        log.info(
            "UPDATE note %s: field '%s' <- contents of grammar note %s (id '%s')",
            nid, MINING_COPY_FIELD, grammar_nid, gid,
        )
        invoke("updateNoteFields", note={"id": nid, "fields": {MINING_COPY_FIELD: contents}})
        updated += 1

    log.info("Done. updated=%d unchanged=%d no_id=%d id_not_found=%d",
             updated, unchanged, skipped_no_id, skipped_missing)


if __name__ == "__main__":
    main()
  