"""Set up explicit voice approval for tests of downstream production behavior."""
import hashlib
import json
import os
from unittest.mock import patch
import wave

from studio import engine


def approve_cast(studio, chapter_id=None):
    state, _ = studio._review_target(chapter_id)
    roles = {role['id']: role for role in state['roles']}
    for row in studio.voice_review(chapter_id)['roles']:
        if row['status'] == 'confirmed':
            continue
        if row['status'] == 'missing':
            # Install a short real PCM fixture in the same format as a script pack.
            sample = studio.data_dir / 'fixture-sample.wav'
            with wave.open(str(sample), 'wb') as out:
                out.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                out.writeframes(b'\x00\x08\x00\xf8' * 2400)
            with patch.dict(os.environ, {'AIREAD_ROOT': str(studio.model_root), 'AIREAD_DATA': str(studio.data_dir)}):
                identity = engine.import_anchor(roles[row['roleId']], sample, '测试声音。')
            if state['model'] == 'qwen3':
                marker = studio.data_dir / 'voice-anchors' / identity / 'qwen3.json'
                marker.write_text(json.dumps({'version': 1, 'sha256': hashlib.sha256(sample.read_bytes()).hexdigest()}), encoding='utf-8')
        current = next(r for r in studio.voice_review(chapter_id)['roles'] if r['roleId'] == row['roleId'])
        studio.confirm_voice({'rev': state['rev'], 'roleId': row['roleId'], 'chapterId': chapter_id,
                              'sampleToken': current['sampleToken']})
