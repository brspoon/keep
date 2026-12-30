import copy
import datetime
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import preview_deadlines as deadlines


class PreviewDeadlineTests(unittest.TestCase):
    def test_reads_policy_at_exact_development_sha(self):
        sha = 'a' * 40
        with patch.object(deadlines.subprocess, 'check_output', side_effect=[sha + '\n', b'{}']) as get:
            self.assertEqual(deadlines.development_policy(), (sha, {}))
            self.assertIn('/git/ref/heads/brspoon/develop', get.call_args_list[0].args[0][2])
            self.assertIn('/contents/docs/image-exceptions.json?ref=' + sha, get.call_args.args[0][2])
        with patch.object(deadlines.subprocess, 'check_output', return_value='main') as get:
            with self.assertRaises(ValueError):
                deadlines.development_policy()
            get.assert_called_once()

    def test_new_and_changed_deadlines_are_reported_without_repeating_main(self):
        main = json.loads((ROOT / 'docs/image-exceptions.json').read_bytes())
        development = copy.deepcopy(main)
        today = datetime.date(2026, 12, 30)
        self.assertEqual(deadlines.additional_warnings(main, development, today), [])
        main['scout_exceptions'].pop('OVE-20261229-0001')
        rule = development['scout_exceptions']['CVE-2026-107891']
        rule['review']['deadline'] = '2027-01-02'
        warnings = deadlines.additional_warnings(main, development, today)
        self.assertEqual([(w['id'], w['deadline']) for w in warnings],
                         [('CVE-2026-107891', '2027-01-02'), ('OVE-20261229-0001', '2027-01-06')])
        rule['review']['deadline'] = 'invalid'
        with self.assertRaises(ValueError):
            deadlines.additional_warnings(main, development, today)
