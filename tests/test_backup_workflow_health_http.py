import http.client
import json
import unittest
from io import BytesIO
from unittest.mock import patch

from scripts.check_backup_workflow_health import _github_get


class GitHubGetTransportRetryTests(unittest.TestCase):
    def test_retries_remote_disconnect_and_returns_valid_json(self):
        response = BytesIO(json.dumps({"workflow_runs": []}).encode("utf-8"))
        response.status = 200
        with patch(
            "scripts.check_backup_workflow_health.urllib.request.urlopen",
            side_effect=[http.client.RemoteDisconnected("remote closed connection"), response],
        ) as urlopen:
            with patch("scripts.check_backup_workflow_health.time.sleep"):
                self.assertEqual(_github_get("https://api.github.com/repos/o/r", "token"), {"workflow_runs": []})
        self.assertEqual(urlopen.call_count, 2)

    def test_does_not_retry_http_error_responses(self):
        from urllib.error import HTTPError
        error = HTTPError("https://api.github.com/repos/o/r", 403, "Forbidden", {}, None)
        with patch(
            "scripts.check_backup_workflow_health.urllib.request.urlopen",
            side_effect=error,
        ) as urlopen:
            with self.assertRaises(HTTPError):
                _github_get("https://api.github.com/repos/o/r", "token")
        self.assertEqual(urlopen.call_count, 1)


if __name__ == "__main__":
    unittest.main()
