import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import useradderbot


def user(number: int) -> dict[str, str]:
    return {
        "username": f"user{number}",
        "user_id": str(number),
        "access_hash": str(number * 10),
        "group": "source",
        "group_id": "1",
    }


class AdderDistributionTests(unittest.TestCase):
    def test_each_account_receives_the_configured_number_of_users(self):
        with tempfile.TemporaryDirectory() as directory:
            assignments, remaining = useradderbot.distribute_users(
                [user(index) for index in range(125)],
                ["+111", "+222"],
                40,
                Path(directory),
            )

            self.assertEqual(len(assignments), 2)
            self.assertEqual(
                len(useradderbot.read_users(assignments[0].path)),
                40,
            )
            self.assertEqual(
                len(useradderbot.read_users(assignments[1].path)),
                40,
            )
            self.assertEqual(len(remaining), 45)

    def test_worker_command_does_not_contain_api_credentials(self):
        fake_process = Mock(pid=123)
        assignment = useradderbot.Assignment(
            "+111",
            Path("/tmp/members.csv"),
            [user(1)],
        )
        with patch.object(
            useradderbot.subprocess,
            "Popen",
            return_value=fake_process,
        ) as popen:
            launched, failed = useradderbot.launch_workers(
                [assignment],
                {"+111": "-10042"},
            )

        command = popen.call_args.args[0]
        self.assertEqual(
            command[-4:],
            ["--worker", "+111", "/tmp/members.csv", "-10042"],
        )
        self.assertNotIn("api_id", command)
        self.assertNotIn("api_hash", command)
        self.assertEqual(launched, ["+111"])
        self.assertEqual(failed, [])

    def test_failed_worker_is_returned_for_csv_recovery(self):
        assignment = useradderbot.Assignment(
            "+111",
            Path("/tmp/members.csv"),
            [user(1)],
        )
        with patch.object(
            useradderbot.subprocess,
            "Popen",
            side_effect=OSError("cannot launch"),
        ):
            launched, failed = useradderbot.launch_workers(
                [assignment],
                {"+111": "-10042"},
            )

        self.assertEqual(launched, [])
        self.assertEqual(failed, [assignment])


if __name__ == "__main__":
    unittest.main()
