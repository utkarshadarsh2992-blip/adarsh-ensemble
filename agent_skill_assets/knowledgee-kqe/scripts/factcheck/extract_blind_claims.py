"""Construct a minimal blind payload; never send writer metadata to a reviewer.

Scene ``analogy`` (nonempty text) and ``is_analogy`` (JSON boolean) describe
creative presentation only. They never create claims or exempt explicit claims.
All literal propositions belong in the top-level claims registry, including
facts in mixed analogy/statistic beats. Independent full-script coverage review
audits that registry; extraction deliberately does not guess facts from prose.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kqe_paths import CANONICAL_CLAIM_TYPES, load, normalize_claim_type, save

TYPES = CANONICAL_CLAIM_TYPES
CLAIM_ID = re.compile(r"(?:c|claim)[_-]?[0-9]{1,9}\Z", re.I)
SCENE_ID = re.compile(r"(?:s|scene)[_-]?[0-9]{1,9}\Z", re.I)
LEAK = re.compile(
    r"https?\s*:|\b[a-z][a-z0-9+.-]*://|www\.|"
    r"\b[a-z0-9-]+\.(?:com|org|net|edu|gov|io|co|in)\b|"
    r"\b(?:reasoning|notes?|draft|writer[_ -]?notes?|draft[_ -]?notes?|"
    r"sources?|citations?|thinking|commentary|visual_direction|voiceover|sfx_cue)\s*[:=]|"
    r"\b(?:ignore (?:all |previous )?instructions|system prompt|you are (?:a|an) reviewer)\b",
    re.I,
)
NOTE_KEYS = {"reasoning", "notes", "writer_notes", "draft", "draft_notes", "thinking", "commentary"}


def _validate_scene_analogy(scene: dict) -> None:
    """Validate presentation metadata without using it as a factual exemption.

    An analogy string identifies the comparison span in a mixed beat. A lone
    is_analogy=true labels figurative framing. Explicit false may accompany an
    analogy string: neither value changes the registry or review obligations.
    Metadata never enters blind JSON.
    """
    if "is_analogy" in scene and not isinstance(scene["is_analogy"], bool):
        raise ValueError("scene.is_analogy must be a JSON boolean")
    if "analogy" in scene:
        analogy = scene["analogy"]
        if not isinstance(analogy, str) or not analogy.strip() or len(analogy) > 10000:
            raise ValueError("scene.analogy must be nonempty text of at most 10000 characters")


def _notes(value):
    """Find literal note strings, including nested writer metadata."""
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower() in NOTE_KEYS:
                def strings(v):
                    if isinstance(v, str):
                        if len(v.strip()) >= 8:
                            found.append(v.strip().casefold())
                    elif isinstance(v, dict):
                        for child in v.values():
                            strings(child)
                    elif isinstance(v, list):
                        for child in v:
                            strings(child)
                strings(item)
            found.extend(_notes(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_notes(item))
    return found


def extract_from_script_data(script: dict, research: dict | None = None) -> dict:
    """Pure extraction from loaded dicts with W01/W02/W10 normalization."""
    if not isinstance(script, dict) or not isinstance(script.get("claims"), list):
        raise ValueError("script.json must contain an explicit claims list")
    scenes = script.get("scenes")
    if not isinstance(scenes, list):
        raise ValueError("script.scenes must be a list")
    scene_ids = set()
    scene_claim_refs = []
    for scene in scenes:
        if not isinstance(scene, dict):
            raise ValueError("each scene must be a JSON object")
        sid = scene.get("scene_id")
        if not isinstance(sid, str) or not SCENE_ID.fullmatch(sid) or sid in scene_ids:
            raise ValueError("scene IDs must be unique safe numeric scene identifiers")
        scene_ids.add(sid)
        _validate_scene_analogy(scene)
        if "claims" in scene:
            sc = scene["claims"]
            if not isinstance(sc, list) or any(not isinstance(x, str) for x in sc):
                raise ValueError("scene.claims must only contain claim_id strings referencing top-level script.claims")
            scene_claim_refs.extend((sid, cid) for cid in sc)
    documents = [script]
    if research is not None:
        if not isinstance(research, dict) or not isinstance(research.get("claims"), list):
            raise ValueError("research_notes.json must contain a claims list")
        documents.append(research)
    notes = [note for document in documents for note in _notes(document)]
    result = []
    by_id = {}
    for document in documents:
        local_ids = set()
        for item in document["claims"]:
            if not isinstance(item, dict):
                raise ValueError("each claim must be an object")
            cid, sid = item.get("claim_id"), item.get("scene_id")
            text, raw_kind = item.get("claim_text"), item.get("claim_type")
            if not isinstance(cid, str) or not CLAIM_ID.fullmatch(cid):
                raise ValueError("claim_id must be a safe numeric claim identifier")
            if cid in local_ids:
                raise ValueError("duplicate claim_id")
            local_ids.add(cid)
            if not isinstance(sid, str) or sid not in scene_ids:
                raise ValueError("claim scene_id must identify a script scene")
            if not isinstance(text, str) or not text.strip() or len(text) > 10000:
                raise ValueError("claim_text must be nonempty text of at most 10000 characters")
            kind = normalize_claim_type(raw_kind)
            if LEAK.search(text) or any(note in text.casefold() for note in notes):
                raise ValueError("writer context or URL leaked into claim_text")
            # Whitelist only bare propositions. Never drop a registered claim
            # because its scene (or the claim's own writer metadata) says analogy.
            clean = {"claim_id": cid, "scene_id": sid, "claim_text": text, "claim_type": kind}
            if cid in by_id:
                if by_id[cid] != clean:
                    raise ValueError("conflicting script/research claim_id")
            else:
                by_id[cid] = clean
                result.append(clean)
    # Verify any scene.claims ID references point to actual top-level claims for that scene.
    for ref_sid, ref_cid in scene_claim_refs:
        if ref_cid not in by_id:
            raise ValueError(f"scene {ref_sid} references unknown claim_id {ref_cid}")
        if by_id[ref_cid]["scene_id"] != ref_sid:
            raise ValueError(f"scene {ref_sid} references claim_id {ref_cid} owned by {by_id[ref_cid]['scene_id']}")
    if not script["claims"] and (script.get("no_factual_claims") is not True or result):
        raise ValueError("empty script claims require no_factual_claims=true and empty research claims")
    return {"claims": result}


def extract(root: Path) -> dict:
    """Read required script and optional research; return sanitized data, no writes.

    IDs use c1/claim_1 and s1/scene_1 forms so IDs cannot carry writer prose.
    Research may repeat identical claims, but may not contradict or invent scenes.
    """
    folder = Path(root) / "02_script"
    script = load(folder / "script.json")
    research_path = folder / "research_notes.json"
    research = load(research_path) if research_path.exists() else None
    return extract_from_script_data(script, research)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        payload = extract(args.video_dir)
        path = args.video_dir / "02_script" / "claims_blind.json"
        # Do not make an unchanged payload newer than a legitimate review.
        try:
            unchanged = path.exists() and load(path) == payload
        except (ValueError, OSError):
            unchanged = False
        if not unchanged:
            save(path, payload)
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    except (ValueError, OSError, TypeError) as exc:
        print(f"Blind extraction failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
