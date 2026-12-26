"""Deterministic attestation & schema gate for MP4-bound watch/listen review.

IMPORTANT: This module is a pure schema/digest attestation gate — it does NOT perform
automated video/audio playback, multimodal inspection, or signing. A human or multimodal
reviewer must actually watch and listen to the rendered MP4 and record verified evidence.
"""
from __future__ import annotations

import re

FIELDS = {
    'watch': ('frame_1_motion', 'broll_script_location', 'captions_hud_safe_no_overlap',
              'maps_3d_crisp', 'smooth_60fps'),
    'listen': ('vo_pronunciation_pacing_tone', 'no_cuts_or_glitches',
               'rising_bgm_and_clean_ducking', 'ui_cut_sfx_on_beat'),
}


def required(plan):
    # Legacy manifests with neither marker retain the v3 contract. A false toggle
    # cannot downgrade a v4 job. A supplied checklist is always validated.
    return (str(plan.get('editor_version', '')).strip().lower() in ('4', '4.0', 'v4')
            or 'require_multimodal_av_check' in plan)


def checklist(mp4_sha256=''):
    return {'mp4_sha256': mp4_sha256, 'checked_by': '',
            'watched_full_mp4': False, 'listened_full_mp4': False,
            **{group: {field: {'status': 'PENDING', 'evidence': ''} for field in fields}
               for group, fields in FIELDS.items()}}


def validate(block, mp4_sha256, editor=''):
    """Return (incomplete, observed flaws); pending evidence is not an edit attempt."""
    pending, failed = [], []
    if not isinstance(block, dict):
        return ['multimodal_av_check required: watch AND listen to the entire MP4'], failed
    if (not isinstance(mp4_sha256, str) or not re.fullmatch('[a-f0-9]{64}', mp4_sha256)
            or block.get('mp4_sha256') != mp4_sha256):
        pending.append('multimodal_av_check: stale or missing MP4 digest')
    who = block.get('checked_by')
    if (not isinstance(who, str) or not who.strip() or
            (editor and who.strip().casefold() != str(editor).strip().casefold())):
        pending.append('multimodal_av_check.checked_by must identify the editor')
    for key in ('watched_full_mp4', 'listened_full_mp4'):
        if block.get(key) is not True:
            pending.append('multimodal_av_check.' + key + ' must be true')
    for group, fields in FIELDS.items():
        data = block.get(group)
        for key in fields:
            name = f'multimodal_av_check.{group}.{key}'
            item = data.get(key) if isinstance(data, dict) else None
            if not isinstance(item, dict) or item.get('status') not in ('PASS','FAIL'):
                pending.append(name + ' incomplete')
                continue
            evidence = item.get('evidence')
            if not isinstance(evidence, str) or not evidence.strip():
                pending.append(name + ' needs playback evidence')
            if item['status'] == 'FAIL':
                failed.append(f'{name}: {evidence}')
    return pending, failed
