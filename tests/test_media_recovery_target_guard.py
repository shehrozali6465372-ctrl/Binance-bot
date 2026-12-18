import unittest
from unittest.mock import patch


class _Result:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return (self.value,)


class _Connection:
    def __init__(self, database='binance_publisher_production', ssl_in_use=True):
        self.database = database
        self.pgconn = type('PGConn', (), {'ssl_in_use': ssl_in_use})()
        self.closed = False
        self.calls = []

    def execute(self, sql):
        self.calls.append(sql)
        return _Result(self.database)

    def close(self):
        self.closed = True


class MediaRecoveryTargetGuardTests(unittest.TestCase):
    def test_strips_surrounding_whitespace_from_dsn_before_parse_and_connect(self):
        from scripts.recover_media_upload_tickets import validate_media_recovery_target

        dsn = "postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require"
        padded_dsn = f" \n{dsn}\n "
        parsed = {
            "dbname": "binance_publisher_production",
            "host": "db.example.test",
            "sslmode": "verify-full",
            "channel_binding": "require",
        }
        conn = _Connection()
        with patch("scripts.recover_media_upload_tickets.conninfo_to_dict", return_value=parsed) as parse:
            with patch("scripts.recover_media_upload_tickets.connect", return_value=conn) as connect:
                validate_media_recovery_target(padded_dsn, "db.example.test", "binance_publisher_production")

        parse.assert_called_once_with(dsn)
        self.assertEqual(connect.call_args.args[0], dsn)
        self.assertTrue(conn.closed)

    def test_requires_exact_allowlisted_database_host_and_verify_full(self):
        from scripts.recover_media_upload_tickets import validate_media_recovery_target

        dsn = 'postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require'
        conn = _Connection()
        with patch('scripts.recover_media_upload_tickets.connect', return_value=conn) as connect:
            validate_media_recovery_target(dsn, 'db.example.test', 'binance_publisher_production')
        self.assertTrue(conn.closed)
        self.assertEqual(conn.calls, ['SELECT current_database() AS current_database'])
        self.assertEqual(connect.call_args.kwargs['options'], '-c default_transaction_read_only=on')

    def test_rejects_sslmode_require_before_connect(self):
        from scripts.recover_media_upload_tickets import validate_media_recovery_target

        dsn = 'postgresql://user:password@db.example.test/binance_publisher_production?sslmode=require&channel_binding=require'
        with patch('scripts.recover_media_upload_tickets.connect') as connect:
            with self.assertRaisesRegex(RuntimeError, 'verify-full'):
                validate_media_recovery_target(dsn, 'db.example.test', 'binance_publisher_production')
        connect.assert_not_called()

    def test_rejects_wrong_database_or_host_before_connect(self):
        from scripts.recover_media_upload_tickets import validate_media_recovery_target

        dsn = 'postgresql://user:password@db.example.test/binance_onchain_test?sslmode=verify-full&channel_binding=require'
        with patch('scripts.recover_media_upload_tickets.connect') as connect:
            with self.assertRaisesRegex(RuntimeError, 'database allowlist mismatch'):
                validate_media_recovery_target(dsn, 'db.example.test', 'binance_publisher_production')
            with self.assertRaisesRegex(RuntimeError, 'host allowlist'):
                validate_media_recovery_target(
                    'postgresql://user:password@other.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require',
                    'db.example.test', 'binance_publisher_production',
                )
        connect.assert_not_called()

    def test_rejects_database_identity_mismatch_and_missing_client_tls(self):
        from scripts.recover_media_upload_tickets import validate_media_recovery_target

        dsn = 'postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require'
        with patch('scripts.recover_media_upload_tickets.connect', return_value=_Connection(database='postgres')):
            with self.assertRaisesRegex(RuntimeError, 'connected database'):
                validate_media_recovery_target(dsn, 'db.example.test', 'binance_publisher_production')
        with patch('scripts.recover_media_upload_tickets.connect', return_value=_Connection(ssl_in_use=False)):
            with self.assertRaisesRegex(RuntimeError, 'client TLS'):
                validate_media_recovery_target(dsn, 'db.example.test', 'binance_publisher_production')

    def test_entrypoint_skips_before_external_access_when_media_recovery_is_disabled(self):
        import contextlib
        import io
        import os
        from scripts.recover_media_upload_tickets import main

        stderr = io.StringIO()
        env = {
            "MEDIA_RECOVERY_ENABLED": "false",
            "POSTGRES_DSN": "postgresql://invalid",
            "POSTGRES_ALLOWED_HOST": "db.example.test",
            "SQUARE_API_KEY": "test-key",
        }
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.recover_media_upload_tickets.validate_media_recovery_target") as target:
                with patch("scripts.recover_media_upload_tickets.media_ticket_cipher_from_env") as cipher:
                    with contextlib.redirect_stderr(stderr):
                        result = main([])
        self.assertEqual(result, 0)
        self.assertIn("MEDIA_RECOVERY_ENABLED", stderr.getvalue())
        target.assert_not_called()
        cipher.assert_not_called()

    def test_entrypoint_fails_closed_when_database_allowlist_is_missing(self):
        import contextlib
        import io
        import os
        from scripts.recover_media_upload_tickets import main

        stderr = io.StringIO()
        env = {
            "MEDIA_RECOVERY_ENABLED": "true",
            "POSTGRES_DSN": "postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require",
            "POSTGRES_ALLOWED_HOST": "db.example.test",
            "POSTGRES_ALLOWED_DATABASE": "",
            "SQUARE_API_KEY": "test-key",
        }
        with patch.dict(os.environ, env, clear=True):
            with patch("scripts.recover_media_upload_tickets.connect") as connect:
                with contextlib.redirect_stderr(stderr):
                    result = main([])
        self.assertEqual(result, 2)
        self.assertIn("POSTGRES_ALLOWED_DATABASE", stderr.getvalue())
        connect.assert_not_called()


class MediaRecoveryReadOnlyIdentityTests(unittest.TestCase):
    class IdentityConnection:
        def __init__(self, *, user="binance_backup_reader", read_only="on", is_superuser=False, can_create_roles=False, can_create_databases=False, can_replicate=False, bypasses_rls=False):
            self.pgconn = type("PGConn", (), {"ssl_in_use": True})()
            self.user = user
            self.read_only = read_only
            self.is_superuser = is_superuser
            self.can_create_roles = can_create_roles
            self.can_create_databases = can_create_databases
            self.can_replicate = can_replicate
            self.bypasses_rls = bypasses_rls
            self.closed = False
            self.calls = []

        def execute(self, sql):
            self.calls.append(sql)
            class IdentityResult:
                def fetchone(inner_self):
                    return {
                        "current_database": "binance_publisher_production",
                        "current_user": self.user,
                        "transaction_read_only": self.read_only,
                        "is_superuser": self.is_superuser,
                        "can_create_roles": self.can_create_roles,
                        "can_create_databases": self.can_create_databases,
                        "can_replicate": self.can_replicate,
                        "bypasses_rls": self.bypasses_rls,
                    }
            return IdentityResult()

        def close(self):
            self.closed = True

    def _validate(self, conn):
        from scripts.recover_media_upload_tickets import collect_media_recovery_monitoring
        dsn = "postgresql://user:password@db.example.test/binance_publisher_production?sslmode=verify-full&channel_binding=require"
        parsed = {
            "dbname": "binance_publisher_production",
            "host": "db.example.test",
            "sslmode": "verify-full",
            "channel_binding": "require",
        }
        with patch("scripts.recover_media_upload_tickets.conninfo_to_dict", return_value=parsed):
            with patch("scripts.recover_media_upload_tickets.connect", return_value=conn):
                with patch("scripts.recover_media_upload_tickets.monitor_media_upload_backlog", return_value={}):
                    return collect_media_recovery_monitoring(dsn, "db.example.test", "binance_publisher_production")

    def test_accepts_only_expected_backup_reader_in_read_only_non_privileged_session(self):
        conn = self.IdentityConnection()
        metrics = self._validate(conn)
        self.assertTrue(conn.closed)
        self.assertTrue(any("current_user" in sql and "transaction_read_only" in sql for sql in conn.calls))
        self.assertEqual(metrics["database_host"], "db.example.test")
        self.assertEqual(metrics["database_name"], "binance_publisher_production")
        self.assertEqual(metrics["database_role"], "binance_backup_reader")
        self.assertIs(metrics["database_read_only"], True)

    def test_rejects_unexpected_database_role(self):
        conn = self.IdentityConnection(user="binance_publisher_owner")
        with self.assertRaisesRegex(RuntimeError, "role identity mismatch"):
            self._validate(conn)
        self.assertTrue(conn.closed)

    def test_rejects_session_without_read_only_transaction_default(self):
        conn = self.IdentityConnection(read_only="off")
        with self.assertRaisesRegex(RuntimeError, "read-only transaction mode"):
            self._validate(conn)
        self.assertTrue(conn.closed)

    def test_rejects_privileged_backup_reader_role_attributes(self):
        conn = self.IdentityConnection(can_create_roles=True)
        with self.assertRaisesRegex(RuntimeError, "least-privilege"):
            self._validate(conn)
        self.assertTrue(conn.closed)
