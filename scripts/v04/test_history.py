"""Isolated tests of the v0.4 G2 comparison. No new acceptance inputs."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from history_expect import differences, versioned, write_diff
from history_identity import SUBJECTS, tag


class Comparison(unittest.TestCase):
    def setUp(self):
        self.before = {symbol: tag([symbol, 3]) for symbol in SUBJECTS}
        self.after = {symbol: tag([symbol, 4]) for symbol in SUBJECTS}
        self.rows = {'control': {'rules': 'v0.3', 'other': 9}}
        for n, (symbol, (group, label, _)) in enumerate(SUBJECTS.items()):
            key = f'ce@{n}'
            saved = dict(identity=self.before[symbol], symbol=symbol, minimal={'sequence': [1]})
            self.rows[key] = saved
            for name in ([label, 'same-seed'] if label == 'atomic' else [label]):
                l2 = dict(ce_id=key, counterexample=deepcopy(saved))
                self.rows[group+'/'+name] = dict(response=dict(l2=l2))

    def test_identity_only(self):
        snapshot = deepcopy(self.rows)
        out = versioned(self.rows, self.before, self.after)
        self.assertEqual(snapshot, self.rows)
        self.assertEqual(out['control'], snapshot['control'])
        changes = [path for path, _ in differences(snapshot, out)]
        self.assertEqual(len(changes), 7)
        self.assertTrue(all(p.endswith('.identity') for p in changes))

    def test_reject_broken_binding(self):
        for key in ['ce@0', 'pilot/atomic', 'pilot/same-seed']:
            rows = deepcopy(self.rows)
            if key.startswith('ce@'):
                rows[key]['identity'] = self.after['queue::cancel']
            else:
                rows[key]['response']['l2']['ce_id'] = 'ce@1'
            with self.assertRaises(AssertionError):
                versioned(rows, self.before, self.after)

    def test_diff_redaction(self):
        good = self.rows['pilot/atomic']
        bad = deepcopy(good)
        ce = bad['response']['l2']['counterexample']
        ce['identity'] = 'private-value'
        ce['minimal']['sequence'][0] = True
        ce['private-label'] = ['private-value']
        changes = list(differences(good, bad))
        self.assertEqual(len(changes), 3)
        with tempfile.TemporaryDirectory() as d:
            write_diff(Path(d), 'v0.4', 'pilot/atomic', changes)
            doc = (Path(d)/'v0.4.diff.jsonl').read_text()
            self.assertIn('response.l2.counterexample.identity', doc)
            self.assertIn('minimal.sequence[0]', doc)
            self.assertNotIn('private', doc)


if __name__ == '__main__':
    unittest.main()
