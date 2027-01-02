import unittest

from scripts.pg18_role_connection_preflight import acceptance_sql, validate_config, validate_acceptance_row


class PG18ConnectionPreflightTests(unittest.TestCase):
    def config(self, **overrides):
        values = {
            'dsn': 'postgresql://binance_publisher_migration_login:pw@ep-noisy-cake-bredjxqk.c-6.ap-southeast-1.aws.neon.tech/binance_pg18_role_restore_acceptance_20261230?sslmode=verify-full&channel_binding=require',
            'expected_host': 'ep-noisy-cake-bredjxqk.c-6.ap-southeast-1.aws.neon.tech',
            'expected_database': 'binance_pg18_role_restore_acceptance_20261230',
            'expected_role': 'binance_publisher_migration_login',
        }
        values.update(overrides)
        return values

    def test_accepts_exact_pinned_pg18_migration_login_target(self):
        validate_config(self.config())

    def test_rejects_wrong_host_database_or_role(self):
        cases = (
            {'dsn': 'postgresql://binance_publisher_migration_login:pw@wrong.example/binance_pg18_role_restore_acceptance_20261230?sslmode=verify-full&channel_binding=require'},
            {'dsn': 'postgresql://binance_publisher_migration_login:pw@ep-noisy-cake-bredjxqk.c-6.ap-southeast-1.aws.neon.tech/other?sslmode=verify-full&channel_binding=require'},
            {'dsn': 'postgresql://binance_publisher_owner:pw@ep-noisy-cake-bredjxqk.c-6.ap-southeast-1.aws.neon.tech/binance_pg18_role_restore_acceptance_20261230?sslmode=verify-full&channel_binding=require'},
        )
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                validate_config(self.config(**case))

    def test_requires_verify_full_and_channel_binding(self):
        for suffix in ('?sslmode=require&channel_binding=require', '?sslmode=verify-full'):
            with self.subTest(suffix=suffix), self.assertRaises(ValueError):
                validate_config(self.config(dsn=self.config()['dsn'].split('?')[0] + suffix))

    def test_rejects_duplicate_tls_security_query_parameters(self):
        base = self.config()["dsn"].split("?")[0]
        cases = (
            base + "?sslmode=verify-full&sslmode=disable&channel_binding=require",
            base + "?sslmode=verify-full&channel_binding=require&channel_binding=disable",
            base + "?sslmode=verify-full&sslmode=verify-full&channel_binding=require",
        )
        for dsn in cases:
            with self.subTest(dsn=dsn), self.assertRaises(ValueError):
                validate_config(self.config(dsn=dsn))

    def test_accepts_only_fully_verified_role_and_membership_snapshot(self):
        row = {
            'database_name': 'binance_pg18_role_restore_acceptance_20261230',
            'role_name': 'binance_publisher_migration_login',
            'user_object_count': 0, 'server_version_num': 180007,
            'login': True, 'inherit': False, 'superuser': False,
            'createdb': False, 'createrole': False, 'replication': False, 'bypassrls': False,
            'migrator_login': True, 'migrator_inherit': True,
            'app_login': True, 'app_inherit': True, 'app_elevated': True,
            'migration_set_membership_exact': True,
            'login_membership_free_except_migrator': True, 'app_membership_free': True,
            'migrator_membership_exact': True, 'database_owner_correct': True, 'migration_can_set_migrator': True,
            'owner_admin_membership_exact': True,
            'app_is_migrator_member': False,
            'migrator_public_create': True,
            'app_public_create': False,
        }
        validate_acceptance_row(row)

    def test_sql_requires_exact_migrator_membership_set_and_grantors(self):
        sql = acceptance_sql()
        self.assertIn('count(*)=2 AND bool_and(', sql)
        self.assertIn("g.rolname='cloud_admin' AND m.member='binance_publisher_owner'::regrole", sql)
        self.assertIn("g.rolname='binance_publisher_owner' AND m.member='binance_publisher_migration_login'::regrole", sql)
        self.assertIn("WHERE m.roleid='binance_publisher_migrator'::regrole", sql)

    def test_rejects_unexpected_role_membership_or_nonempty_target(self):
        base = {
            'database_name': 'binance_pg18_role_restore_acceptance_20261230',
            'role_name': 'binance_publisher_migration_login',
            'user_object_count': 0, 'server_version_num': 180007,
            'login': True, 'inherit': False, 'superuser': False,
            'createdb': False, 'createrole': False, 'replication': False, 'bypassrls': False,
            'migrator_login': True, 'migrator_inherit': True,
            'app_login': True, 'app_inherit': True, 'app_elevated': True,
            'migration_set_membership_exact': True,
            'login_membership_free_except_migrator': True, 'app_membership_free': True,
            'migrator_membership_exact': True, 'database_owner_correct': True, 'migration_can_set_migrator': True,
            'owner_admin_membership_exact': True,
            'app_is_migrator_member': False,
            'migrator_public_create': True,
            'app_public_create': False,
        }
        for key, value in (('user_object_count', 1), ('server_version_num', 170009), ('app_is_migrator_member', True),
                           ('migration_set_membership_exact', False), ('owner_admin_membership_exact', False), ('login_membership_free_except_migrator', False),
                           ('app_membership_free', False), ('migrator_membership_exact', False),
                           ('database_owner_correct', False), ('migration_can_set_migrator', False),
                           ('app_public_create', True), ('login', False)):
            changed = dict(base, **{key: value})
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                validate_acceptance_row(changed)

    def test_workflow_is_manual_owner_only_secret_scoped_and_never_runs_restore(self):
        from pathlib import Path
        workflow = Path('.github/workflows/manual-pg18-role-connection-preflight.yml').read_text()
        self.assertIn('workflow_dispatch:', workflow)
        self.assertIn('name: backup-restore', workflow)
        self.assertIn('secrets.BACKUP_RESTORE_POSTGRES_DSN_PG18_ACCEPTANCE', workflow)
        self.assertIn('github.triggering_actor', workflow)
        self.assertIn('can_admins_bypass == false', workflow)
        self.assertIn("branch_policies[0].name == \"main\"", workflow)
        self.assertIn('persist-credentials: false', workflow)
        self.assertIn('python scripts/pg18_role_connection_preflight.py', workflow)
        self.assertNotIn('restore_postgres_from_b2.py', workflow)
        self.assertNotIn('B2_', workflow)
        self.assertNotIn('AGE-', workflow)
        self.assertNotIn('workflow_call:', workflow)


if __name__ == '__main__':
    unittest.main()
