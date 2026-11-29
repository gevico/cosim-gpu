# SPDX-License-Identifier: Apache-2.0
import unittest

from scripts.ci.guest_console import CommandResult
from scripts.ci.run_ttsim import verify_result


class TtsimResultTests(unittest.TestCase):
    output = (
        b"BRISC_ADD test=0 a=17 b=25 expected=42 actual=42 complete=1\n"
        b"BRISC_ADD test=1 a=0 b=0 expected=0 actual=0 complete=1\n"
        b"BRISC_ADD test=2 a=4294967295 b=2 expected=1 actual=1 complete=1\n"
        b"TTSIM_COMPUTE_PASS\n")

    def test_complete_numerical_record(self):
        verify_result(CommandResult(0, self.output))

    def test_rejects_wrong_result_timeout_and_missing_case(self):
        for output in [self.output.replace(b"actual=42", b"actual=41"),
                       self.output.replace(b"complete=1", b"complete=0", 1),
                       self.output.split(b"\n", 1)[1],
                       b"echo TTSIM_COMPUTE_PASS\n"]:
            with self.subTest(output=output):
                with self.assertRaises(RuntimeError):
                    verify_result(CommandResult(0, output))

    def test_failure_exit_cannot_be_masked_by_success_text(self):
        with self.assertRaises(RuntimeError):
            verify_result(CommandResult(1, self.output))
