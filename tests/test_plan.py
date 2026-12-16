import unittest
from lab.cli import plan

class PlanTests(unittest.TestCase):
    def test_defaults(self):
        p = plan('example')
        self.assertEqual(p['budget'], 0)
        self.assertEqual(p['max_iterations'], 3)
        self.assertEqual(len(p['tasks']), 4)
        self.assertTrue(all(t['status'] == 'OPEN' for t in p['tasks']))
    def test_empty(self):
        with self.assertRaises(ValueError):
            plan(' ')
    def test_topic(self):
        self.assertEqual(plan(' example ')['topic'], 'example')
