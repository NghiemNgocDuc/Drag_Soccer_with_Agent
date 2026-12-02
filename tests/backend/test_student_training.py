"""Detached generation, grouped data splits and portable CPU training."""
from copy import deepcopy
import json

import pytest

from models import student_policy as student
from tools.training import soccer_student as training


def group(seed):
    identity = f'{training.GENERATOR_VERSION}:{seed}'
    candidates = []
    for rank, power in enumerate((20, 90)):
        features = [0.0] * student.FEATURE_COUNT
        features[-1] = power / 100
        candidates.append(dict(move=[4, 0.0, float(power)], features=features,
                               value=1000.0 if rank else 0.0, immediate_value=1000.0 if not rank else 0.0,
                               baseline_rank=rank, scored=None))
    row = dict(schema_version=training.DATA_VERSION, feature_version=student.FEATURE_VERSION,
               rules_version=student.RULES_VERSION, feature_count=student.FEATURE_COUNT,
               group_id=identity, sample_id=f'{identity}:0:0', seed=seed, ply=0, side='A',
               mirrored=False, candidates=candidates)
    other = deepcopy(row)
    other.update(sample_id=f'{identity}:0:1', side='B', mirrored=True)
    return dict(group_id=identity, rows=[row, other])


def test_split_keeps_mirrors_together_and_rejects_duplicate_shards(tmp_path):
    for seed in range(12):
        training.atomic_json(tmp_path / f'group-{seed}.json', group(seed))
    partitions, digest = training.load_dataset([tmp_path])
    seen = {}
    for split, rows in partitions.items():
        for row in rows:
            assert seen.setdefault(row['group_id'], split) == split
    assert len(seen) == 12 and len(digest) == 64
    with pytest.raises(ValueError, match='Duplicate seed'):
        training.load_dataset([tmp_path, tmp_path])
    with pytest.raises(ValueError, match='max-samples'):
        training.load_dataset([tmp_path], max_samples=2)


@pytest.mark.parametrize('change', [
    lambda g: g['rows'][0]['candidates'][0].update(value=float('nan')),
    lambda g: g['rows'][0]['candidates'][0].update(move=[6, 0, 90]),
    lambda g: g['rows'][0].update(feature_version='old'),
    lambda g: g['rows'].append(deepcopy(g['rows'][0])),
])
def test_reject_corrupt_training_evidence(change):
    data = group(1)
    change(data)
    with pytest.raises(ValueError):
        training.validate_group(data)


def test_numpy_training_exports_loadable_model_without_activating_it(tmp_path):
    partitions = {key: [] for key in ('train', 'validation', 'test')}
    for seed in range(45):
        data = group(seed)
        partitions[training.split_for(data['group_id'])].extend(data['rows'])
    args = training.parser().parse_args(['train', '--data', str(tmp_path), '--output', str(tmp_path / 'model.json'),
        '--backend', 'numpy', '--device', 'cpu', '--hidden-size', '8', '--epochs', '30',
        '--patience', '30', '--learning-rate', '.01', '--quiet'])
    with student.using_model(None):
        artifact, report = training.train_arrays(partitions, args, 'test-data')
        assert student.get_model() is None
    model = student.load_model(artifact)
    row = partitions['test'][0]
    assert student.predict(model, row['candidates'][1]['features']) > student.predict(model, row['candidates'][0]['features'])
    assert report['partitions']['test']['mean_teacher_regret'] == 0
    assert report['deployment_approved'] is False
    training.atomic_json(tmp_path / 'model.json', artifact)
    assert student.load_model(tmp_path / 'model.json').identifier == model.identifier
    assert not list(tmp_path.glob('*.tmp'))


def test_real_generation_keeps_seed_and_mirror_identity_and_finite_labels():
    data = training.generate_group(7, positions=1, root_candidates=2, reply_candidates=1)
    training.validate_group(data)
    assert len(data['rows']) == 2
    left, right = data['rows']
    assert left['group_id'] == right['group_id'] and left['side'] != right['side']
    assert left['sample_id'] != right['sample_id']
    left_values = sorted(c['value'] for c in left['candidates'])
    assert left_values == pytest.approx(sorted(c['value'] for c in right['candidates']), abs=1e-5)


def test_atomic_write_failure_leaves_previous_file(tmp_path):
    path = tmp_path / 'model.json'
    training.atomic_json(path, {'original': True})
    with pytest.raises(ValueError):
        training.atomic_json(path, {'invalid': float('nan')})
    assert json.loads(path.read_text()) == {'original': True}
    assert not list(tmp_path.glob('*.tmp'))
