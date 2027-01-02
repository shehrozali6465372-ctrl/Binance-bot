import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.restore_postgres_from_b2 import RestoreConfig, restore_target_check_sql, validate_config


class RestoreConfigTests(unittest.TestCase):
    def config(self, **overrides):
        values = dict(
            dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_backup_restore', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key',
            age_identity='test-only-identity', age_recipient='age1' + 'a' * 58,
        )
        values.update(overrides)
        return RestoreConfig(**values)

    def test_accepts_pinned_nonproduction_disposable_target_and_timestamped_object(self):
        validate_config(self.config())

    def test_accepts_migration_login_restore_target_with_separate_migrator_role(self):
        cfg = self.config(
            dsn='postgresql://binance_publisher_migration_login:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_role='binance_publisher_migration_login',
        )
        validate_config(cfg)
        self.assertEqual(cfg.migration_role, 'binance_publisher_migrator')

    def test_rejects_production_host_or_database(self):
        for changes in (
            {'expected_host': 'prod-db.example.neon.tech', 'dsn': 'postgresql://binance_backup_restore:pw@prod-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require'},
            {'expected_database': 'binance_publisher_production', 'dsn': 'postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/binance_publisher_production?sslmode=verify-full&channel_binding=require'},
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'production'):
                validate_config(self.config(**changes))

    def test_rejects_unpinned_target_host_database_or_role(self):
        with self.assertRaisesRegex(ValueError, 'host'):
            validate_config(self.config(dsn='postgresql://binance_backup_restore:pw@other.example/restore_lab?sslmode=verify-full&channel_binding=require'))
        with self.assertRaisesRegex(ValueError, 'database'):
            validate_config(self.config(dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/other?sslmode=verify-full&channel_binding=require'))
        with self.assertRaisesRegex(ValueError, 'role'):
            validate_config(self.config(dsn='postgresql://binance_publisher_app:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require'))

    def test_requires_verified_tls_and_channel_binding(self):
        with self.assertRaisesRegex(ValueError, 'verify-full'):
            validate_config(self.config(dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=require&channel_binding=require'))
        with self.assertRaisesRegex(ValueError, 'channel_binding'):
            validate_config(self.config(dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full'))

    def test_rejects_untrusted_object_filename_or_prefix(self):
        for filename in ('../backup.dump.age', 'other.dump.age', 'binance_publisher_production-20261212T172059Z.dump'):
            with self.subTest(filename=filename), self.assertRaisesRegex(ValueError, 'filename'):
                validate_config(self.config(filename=filename))

    def test_requires_read_only_b2_credentials_and_identity(self):
        with self.assertRaisesRegex(ValueError, 'B2'):
            validate_config(self.config(b2_key=''))
        with self.assertRaisesRegex(ValueError, 'AGE identity'):
            validate_config(self.config(age_identity=''))

    def test_invalid_private_identity_has_safe_actionable_error_without_echoing_secret(self):
        from subprocess import CalledProcessError
        from scripts.restore_postgres_from_b2 import validate_age_identity
        private_value = "AGE-SECRET-KEY-1DO-NOT-LEAK-TEST"
        identity = Path('/tmp/fake-age-identity')
        identity.write_text(private_value)
        try:
            with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=CalledProcessError(1, ['age-keygen'], stderr='no identity found')):
                with self.assertRaisesRegex(ValueError, 'complete AGE private identity') as caught:
                    validate_age_identity(identity, {})
            self.assertNotIn(private_value, str(caught.exception))
        finally:
            identity.unlink(missing_ok=True)

    def test_fresh_restore_role_bootstrap_is_neon_aware_and_separates_app_from_migrator(self):
        template = (Path(__file__).parents[1] / 'scripts/provision_fresh_restore_acceptance_roles.sql.template').read_text()
        self.assertIn("current_user <> 'binance_publisher_owner'", template)
        self.assertIn('CREATE ROLE binance_publisher_migrator', template)
        self.assertIn('CREATE ROLE binance_publisher_app', template)
        self.assertIn('CREATE ROLE binance_publisher_migration_login', template)
        self.assertIn('WITH INHERIT FALSE, SET TRUE', template)
        self.assertIn("grantor.rolname = 'cloud_admin'", template)
        self.assertIn('membership.admin_option IS TRUE', template)
        self.assertIn('membership.inherit_option IS FALSE', template)
        self.assertIn('membership.set_option IS FALSE', template)
        self.assertIn("pg_has_role('binance_publisher_app', 'binance_publisher_migrator', 'MEMBER')", template)
        self.assertNotIn('PASSWORD', template)
        self.assertNotIn('AGE-SECRET-KEY', template)

    def test_restore_target_check_allows_only_implicit_database_owner_membership(self):
        query = restore_target_check_sql()
        self.assertIn("member_role.rolname <> current_user", query)
        self.assertIn("member_role.rolname <> 'pg_database_owner'", query)
        self.assertIn("pg_has_role(current_user, member_role.rolname, 'MEMBER')", query)
        self.assertNotIn("member_role.oid", query)
        self.assertNotIn("sensitive.rolname IN", query)
        self.assertIn("has_schema_privilege(current_user, 'public', 'CREATE')", query)
        for catalog in ("pg_proc", "pg_type", "pg_collation", "pg_operator", "pg_opclass", "pg_opfamily", "pg_conversion", "pg_extension", "pg_event_trigger", "pg_publication", "pg_subscription", "pg_foreign_server", "pg_largeobject_metadata", "pg_db_role_setting", "pg_default_acl"):
            self.assertIn(catalog, query)

    def test_pg18_migration_login_preflight_matches_noinherit_role_definition(self):
        import ast
        import re

        source = (Path(__file__).parents[1] / 'scripts/restore_postgres_from_b2.py').read_text()
        template = (Path(__file__).parents[1] / 'scripts/provision_fresh_restore_acceptance_roles.sql.template').read_text()
        self.assertRegex(template, r"CREATE ROLE binance_publisher_migration_login\s+LOGIN NOINHERIT")
        match = re.search(r"expected_tail = (\[[^\]]+\])", source, re.DOTALL)
        self.assertIsNotNone(match, "migration-login preflight expectations must remain explicit")
        expected_tail = ast.literal_eval(match.group(1))
        self.assertEqual(expected_tail[1:3], ["true", "false"])

    def test_migration_login_preflight_requires_exact_neon_memberships_and_separate_schema_owner(self):
        query = restore_target_check_sql('binance_publisher_migration_login')
        self.assertIn("r.rolname=current_user", query)
        self.assertIn("member_role.rolname NOT IN ('pg_database_owner', 'binance_publisher_migrator')", query)
        self.assertIn("grantor.rolname='binance_publisher_owner'", query)
        self.assertIn("grantor.rolname='cloud_admin'", query)
        self.assertIn("membership.admin_option IS TRUE", query)
        self.assertIn("membership.inherit_option IS FALSE", query)
        self.assertIn("membership.set_option IS FALSE", query)
        self.assertIn("membership.set_option IS TRUE", query)
        self.assertIn("count(*) FILTER (WHERE grantor.rolname='binance_publisher_owner'", query)
        self.assertIn("count(*) FILTER (WHERE grantor.rolname='cloud_admin'", query)
        self.assertIn("SELECT count(*)=1 AND count(*) FILTER (WHERE grantor.rolname='cloud_admin'", query)
        self.assertIn('NOT app.rolinherit', query)
        self.assertIn('NOT migrator.rolinherit', query)
        self.assertIn("has_schema_privilege('binance_publisher_migrator', 'public', 'CREATE')", query)
        self.assertIn("has_schema_privilege('binance_publisher_app', 'public', 'CREATE')", query)
        self.assertIn("pg_has_role('binance_publisher_app', 'binance_publisher_migrator', 'MEMBER')", query)

    def test_fresh_restore_role_bootstrap_is_least_privilege_and_never_embeds_passwords(self):
        template = (Path(__file__).parents[1] / 'scripts/provision_fresh_restore_acceptance_roles.sql.template').read_text()
        self.assertIn('CREATE ROLE binance_publisher_migrator', template)
        self.assertIn('CREATE ROLE binance_publisher_app', template)
        self.assertIn('CREATE ROLE binance_publisher_migration_login', template)
        self.assertIn('CREATE ROLE binance_backup_reader', template)
        self.assertIn('WITH INHERIT FALSE, SET TRUE', template)
        self.assertIn("grantor.rolname = 'cloud_admin'", template)
        self.assertIn("grantor.rolname = 'binance_publisher_owner'", template)
        self.assertIn("pg_has_role('binance_publisher_app', 'binance_publisher_migrator', 'MEMBER')", template)
        self.assertIn('GRANT CONNECT ON DATABASE', template)
        self.assertNotRegex(template, r"(?i)\bPASSWORD\s+(?:'|E')")
        self.assertNotIn('binance_publisher_app TO binance_publisher_migrator', template)

    def test_restore_target_check_allows_only_exact_neon_managed_default_acl_entries(self):
        query = restore_target_check_sql()
        self.assertIn("NOT EXISTS (SELECT 1 FROM pg_default_acl default_acl WHERE NOT (", query)
        self.assertIn("default_acl.defaclrole = (SELECT oid FROM pg_roles WHERE rolname='cloud_admin')", query)
        self.assertIn("default_acl.defaclnamespace = (SELECT oid FROM pg_namespace WHERE nspname='public')", query)
        self.assertIn("default_acl.defaclobjtype = 'S'", query)
        self.assertIn("COALESCE(default_acl.defaclacl::text, '') = '{neon_superuser=r*w*U*/cloud_admin}'", query)
        self.assertIn("default_acl.defaclobjtype = 'r'", query)
        self.assertIn("COALESCE(default_acl.defaclacl::text, '') = '{neon_superuser=a*r*w*d*D*m*/cloud_admin}'", query)
        self.assertNotIn("AND NOT EXISTS (SELECT 1 FROM pg_default_acl) ", query)

    def test_restore_target_subscription_check_is_scoped_to_current_database(self):
        query = restore_target_check_sql()
        self.assertIn("s.subdbid = (SELECT oid FROM pg_database WHERE datname=current_database())", query)
        self.assertIn("s.setdatabase = 0", query)
        self.assertIn("s.setrole IN (0, (SELECT oid FROM pg_roles WHERE rolname=current_user))", query)
        self.assertIn("s.setrole IN (0,", query)
        for catalog in ("pg_ts_config", "pg_ts_dict", "pg_ts_parser", "pg_ts_template", "pg_statistic_ext"):
            self.assertIn(catalog, query)
        self.assertIn("n.nspname NOT LIKE 'pg_temp%'", query)
        self.assertIn("n.nspname NOT LIKE 'pg_toast%'", query)


class RestoreWorkflowSafetyTests(unittest.TestCase):
    def test_restore_workflow_is_manual_default_branch_protected_and_secret_scoped(self):
        workflow = Path('.github/workflows/manual-disposable-database-restore.yml').read_text()
        self.assertIn('workflow_dispatch:', workflow)
        self.assertNotIn('schedule:', workflow)
        self.assertNotIn('pull_request:', workflow)
        self.assertNotIn('push:', workflow)
        self.assertIn('name: backup-restore', workflow)
        self.assertIn('BACKUP_AGE_IDENTITY_PROTECTED', workflow)
        self.assertIn('BACKUP_AGE_RECIPIENT:', workflow)
        self.assertIn('age-keygen', Path('scripts/restore_postgres_from_b2.py').read_text())
        self.assertEqual(workflow.count('secrets.BACKUP_AGE_IDENTITY_PROTECTED'), 1)
        self.assertNotIn('BACKUP_AGE_IDENTITY:', workflow)
        self.assertIn('contents: read', workflow)
        self.assertIn('actions: read', workflow)
        self.assertIn('Enforce owner-only dispatch and protected restore environment', workflow)
        self.assertIn('can_admins_bypass == false', workflow)
        self.assertIn('branch_policies[0].name == \"main\"', workflow)
        self.assertIn('actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1', workflow)
        self.assertIn('postgresql-client-18', workflow)
        self.assertIn('B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8', workflow)
        self.assertIn('/usr/lib/postgresql/18/bin', workflow)

    def test_restore_workflows_require_owner_dispatch_and_reject_environment_reviewers(self):
        for path in (
            '.github/workflows/manual-disposable-database-restore.yml',
            '.github/workflows/manual-verify-age-identity.yml',
            '.github/workflows/disposable-db-connection-acceptance.yml',
        ):
            with self.subTest(path=path):
                workflow = Path(path).read_text()
                self.assertIn('REPOSITORY_OWNER: ${{ github.repository_owner }}', workflow)
                self.assertIn('Only the repository owner may dispatch backup restore operations', workflow)
                self.assertNotIn('BACKUP_RESTORE_EXPECTED_REVIEWER', workflow)
                self.assertNotIn('prevent_self_review', workflow)
                self.assertIn('select(.type == "required_reviewers")', workflow)
                self.assertIn('can_admins_bypass == false', workflow)

    def test_pg18_role_restore_workflow_is_manual_owner_only_and_uses_separate_target_secret(self):
        workflow = (Path(__file__).parents[1] / '.github/workflows/manual-pg18-role-restore-acceptance.yml').read_text()
        self.assertIn('workflow_dispatch:', workflow)
        self.assertNotIn('schedule:', workflow)
        self.assertIn('persist-credentials: false', workflow)
        self.assertIn('TRIGGERING_ACTOR', workflow)
        self.assertIn('github.triggering_actor', workflow)
        self.assertIn('environments/backup-restore', workflow)
        self.assertIn('BACKUP_RESTORE_POSTGRES_DSN_PG18_ACCEPTANCE', workflow)
        self.assertIn('binance_pg18_role_restore_acceptance_20261230', workflow)
        self.assertIn('binance_publisher_migration_login', workflow)
        self.assertIn('binance_publisher_migrator', workflow)
        self.assertNotIn('secrets.BACKUP_RESTORE_POSTGRES_DSN }}', workflow)
        self.assertIn('psycopg[binary]>=3.2,<4', workflow)
        self.assertIn('RCLONE_VERSION=1.76.1', workflow)
        self.assertIn('RCLONE_SIGNING_FINGERPRINT=FBF737ECE9F8AB18604BD2AC93935E02FF3B54FA', workflow)
        self.assertIn('gpg --batch --status-fd 1 --verify SHA256SUMS', workflow)
        self.assertIn('VALIDSIG', workflow)
        self.assertIn('test "$SIGNER_FINGERPRINT" = "$RCLONE_SIGNING_FINGERPRINT"', workflow)
        self.assertNotIn('gpg --batch --verify SHA256SUMS', workflow)
        self.assertIn('sha256sum --check --status', workflow)
        self.assertNotIn('age rclone', workflow)
        self.assertIn('python scripts/probe_b2_restore_key.py', workflow)
        self.assertIn('secrets.B2_READONLY_VERIFIER_KEY_ID', workflow)
        self.assertIn('secrets.B2_READONLY_VERIFIER_KEY', workflow)
        disposable = (Path(__file__).parents[1] / '.github/workflows/manual-disposable-database-restore.yml').read_text()
        self.assertIn('secrets.B2_READONLY_VERIFIER_KEY_ID', disposable)
        self.assertIn('secrets.B2_READONLY_VERIFIER_KEY', disposable)
        self.assertNotIn('secrets.B2_RESTORE_APPLICATION_KEY_ID', disposable)
        self.assertNotIn('secrets.B2_RESTORE_APPLICATION_KEY }}', disposable)
        self.assertNotIn('secrets.B2_RESTORE_APPLICATION_KEY_ID', workflow)
        self.assertNotIn('secrets.B2_RESTORE_APPLICATION_KEY }}', workflow)
        self.assertLess(workflow.index('python scripts/probe_b2_restore_key.py'), workflow.index('python scripts/restore_postgres_from_b2.py'))

    def test_scheduled_backup_never_receives_private_age_identity(self):
        workflow = Path('.github/workflows/daily-database-backup.yml').read_text()
        self.assertNotIn('BACKUP_AGE_IDENTITY', workflow)


class RestoreRunTests(unittest.TestCase):
    def test_reports_psql_preflight_error_without_leaking_dsn_or_password(self):
        from subprocess import CalledProcessError
        from types import SimpleNamespace
        from scripts.restore_postgres_from_b2 import run_restore
        password = 'do-not-log-this-password'
        cfg = RestoreConfig(
            dsn=f'postgresql://binance_backup_restore:{password}@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_backup_restore', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[0] == 'age-keygen':
                return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql':
                raise CalledProcessError(2, command, stderr=f'ERROR: permission denied; password={password}')
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, 'preflight query failed.*permission denied') as caught:
                run_restore(cfg)
        self.assertNotIn(password, str(caught.exception))
        self.assertNotIn(cfg.dsn, str(caught.exception))
        self.assertEqual([command[0] for command in calls], ['age-keygen', 'psql'])
        self.assertFalse(any('--dbname' in command for command in calls))

    def test_refuses_restore_role_without_public_schema_create_before_pg_restore(self):
        from types import SimpleNamespace
        from scripts.restore_postgres_from_b2 import run_restore
        cfg = RestoreConfig(
            dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_backup_restore', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[0] == 'age-keygen':
                return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql':
                return SimpleNamespace(stdout='restore_lab\tbinance_backup_restore\t0\tfalse\tfalse\tfalse\tfalse\tfalse\ttrue\tfalse\ttrue\n')
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, 'CREATE privilege on schema public'):
                run_restore(cfg)
        self.assertEqual([command[0] for command in calls], ['age-keygen', 'psql'])

    def test_refuses_nonempty_database_before_pg_restore_write(self):
        from types import SimpleNamespace
        from scripts.restore_postgres_from_b2 import run_restore
        cfg = RestoreConfig(
            dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_backup_restore', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[0] == 'age-keygen':
                return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql':
                return SimpleNamespace(stdout='restore_lab\tbinance_backup_restore\t1\tfalse\tfalse\tfalse\tfalse\tfalse\ttrue\ttrue\ttrue\n')
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, 'empty-database'):
                run_restore(cfg)
        self.assertEqual([command[0] for command in calls], ['age-keygen', 'psql'])

    def test_refuses_nonrelation_user_objects_before_pg_restore(self):
        from types import SimpleNamespace
        from scripts.restore_postgres_from_b2 import run_restore
        cfg = RestoreConfig(
            dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_backup_restore', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[0] == 'age-keygen':
                return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql':
                return SimpleNamespace(stdout='restore_lab\tbinance_backup_restore\t0\tfalse\tfalse\tfalse\tfalse\tfalse\ttrue\ttrue\tfalse\n')
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, 'non-relation user objects or database settings'):
                run_restore(cfg)
        self.assertEqual([command[0] for command in calls], ['age-keygen', 'psql'])

    def test_success_path_scopes_credentials_and_restores_without_dsn_arguments(self):
        from types import SimpleNamespace
        from scripts.restore_postgres_from_b2 import run_restore
        cfg = RestoreConfig(
            dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_backup_restore', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append((command, env.copy()))
            if command[0] == 'rclone':
                self.assertEqual(env['RCLONE_CONFIG_B2_KEY'], 'read-key')
            else:
                self.assertNotIn('RCLONE_CONFIG_B2_KEY', env)
                self.assertNotIn('BACKUP_AGE_IDENTITY_PROTECTED', env)
                self.assertNotIn('BACKUP_RESTORE_POSTGRES_DSN', env)
            if command[0] == 'age-keygen':
                return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql':
                return SimpleNamespace(stdout='restore_lab\tbinance_backup_restore\t0\tfalse\tfalse\tfalse\tfalse\tfalse\ttrue\ttrue\ttrue\n')
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            self.assertEqual(run_restore(cfg), cfg.filename)
        self.assertEqual([item[0][0] for item in calls], ['age-keygen', 'psql', 'rclone', 'age', 'pg_restore', 'pg_restore'])
        self.assertIn('--single-transaction', calls[-1][0])
        self.assertNotIn(cfg.dsn, str([item[0] for item in calls]))
    def test_refuses_elevated_restore_role_before_restore(self):
        from types import SimpleNamespace
        from scripts.restore_postgres_from_b2 import run_restore
        cfg = RestoreConfig(
            dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_backup_restore', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls=[]
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[0] == 'age-keygen': return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age': Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql':
                return SimpleNamespace(stdout='restore_lab\tbinance_backup_restore\t0\ttrue\tfalse\tfalse\tfalse\tfalse\ttrue\ttrue\ttrue\n')
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, 'least-privilege'):
                run_restore(cfg)
        self.assertEqual([command[0] for command in calls], ['age-keygen','psql'])


    def test_accepts_implicit_pg_database_owner_membership_before_restore(self):
        from types import SimpleNamespace
        from scripts.restore_postgres_from_b2 import run_restore
        cfg = RestoreConfig(
            dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_backup_restore', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls=[]
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[0] == 'age-keygen': return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age': Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql':
                return SimpleNamespace(stdout='restore_lab\tbinance_backup_restore\t0\tfalse\tfalse\tfalse\tfalse\tfalse\ttrue\ttrue\ttrue\n')
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            self.assertEqual(run_restore(cfg), cfg.filename)
        self.assertEqual([command[0] for command in calls], ['age-keygen','psql','rclone','age','pg_restore','pg_restore'])

    def test_refuses_any_unexpected_role_membership_before_restore(self):
        from types import SimpleNamespace
        from scripts.restore_postgres_from_b2 import run_restore
        cfg = RestoreConfig(
            dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_backup_restore', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls=[]
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[0] == 'age-keygen': return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age': Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql':
                return SimpleNamespace(stdout='restore_lab\tbinance_backup_restore\t0\tfalse\tfalse\tfalse\tfalse\tfalse\tfalse\ttrue\ttrue\n')
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, 'least-privilege'):
                run_restore(cfg)
        self.assertEqual([command[0] for command in calls], ['age-keygen','psql'])

    def test_identity_recipient_mismatch_stops_before_b2_download(self):
        from types import SimpleNamespace
        from scripts.restore_postgres_from_b2 import run_restore
        cfg = RestoreConfig(
            dsn='postgresql://binance_backup_restore:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech', expected_role='binance_backup_restore',
            production_database='binance_publisher_production', production_host='prod-db.example.neon.tech',
            bucket='backup-bucket', filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'b' * 58)
        calls=[]
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, 'does not match'):
                run_restore(cfg)
        self.assertEqual([command[0] for command in calls], ['age-keygen'])

    def test_migration_login_restore_uses_migrator_role_applies_acl_and_runs_read_only_audit(self):
        from types import SimpleNamespace
        import json
        from scripts.restore_postgres_from_b2 import run_restore
        password = 'do-not-log-this-password'
        cfg = RestoreConfig(
            dsn=f'postgresql://binance_publisher_migration_login:{password}@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_publisher_migration_login', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append((command, env.copy()))
            if command[0] == 'age-keygen':
                return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql' and '-c' in command:
                fields = [
                    'restore_lab', 'binance_publisher_migration_login', '0',
                    'false', 'false', 'false', 'false', 'false', 'true', 'true',
                    'false', 'false', 'true', 'true', 'binance_publisher_owner',
                    'true', 'true', 'true', 'true', 'true', 'true', 'false', 'true', 'true',
                ]
                return SimpleNamespace(stdout='\t'.join(fields) + '\n')
            if command[0] == 'python':
                return SimpleNamespace(stdout=json.dumps({'status': 'PASS', 'tables': [], 'sequences': []}), returncode=0)
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            self.assertEqual(run_restore(cfg), cfg.filename)
        restore_calls = [command for command, _ in calls if command[0] == 'pg_restore' and '--dbname' in command]
        self.assertEqual(len(restore_calls), 1)
        self.assertIn('--role=binance_publisher_migrator', restore_calls[0])
        grant_calls = [command for command, _ in calls if command[0] == 'psql' and '-f' in command]
        self.assertEqual(len(grant_calls), 1)
        self.assertIn('fresh_migration_runtime_grants.sql', grant_calls[0][-1])
        audit_calls = [(command, env) for command, env in calls if command[0] == 'python']
        self.assertEqual(len(audit_calls), 1)
        self.assertTrue(any('audit_onchain_postgres_roles.py' in arg for arg in audit_calls[0][0]))
        self.assertEqual(audit_calls[0][1]['POSTGRES_DSN'], cfg.dsn)
        self.assertNotIn(password, str([command for command, _ in calls]))


    def test_migration_login_restore_fails_closed_when_post_restore_acl_audit_fails(self):
        from types import SimpleNamespace
        import json
        from scripts.restore_postgres_from_b2 import run_restore
        cfg = RestoreConfig(
            dsn='postgresql://binance_publisher_migration_login:pw@restore-db.example.neon.tech/restore_lab?sslmode=verify-full&channel_binding=require',
            expected_database='restore_lab', expected_host='restore-db.example.neon.tech',
            expected_role='binance_publisher_migration_login', production_database='binance_publisher_production',
            production_host='prod-db.example.neon.tech', bucket='backup-bucket',
            filename='binance_publisher_production-20261212T172059Z.dump.age',
            b2_account='read-account', b2_key='read-key', age_identity='unit-test', age_recipient='age1' + 'a' * 58,
        )
        calls = []
        def fake_run(command, check, env, **kwargs):
            calls.append(command)
            if command[0] == 'age-keygen':
                return SimpleNamespace(stdout='age1' + 'a' * 58 + '\n')
            if command[0] == 'age':
                Path(command[command.index('--output') + 1]).write_bytes(b'archive')
            if command[0] == 'psql' and '-c' in command:
                fields = [
                    'restore_lab', 'binance_publisher_migration_login', '0',
                    'false', 'false', 'false', 'false', 'false', 'true', 'true',
                    'false', 'false', 'true', 'true', 'binance_publisher_owner',
                    'true', 'true', 'true', 'true', 'true', 'true', 'false', 'true', 'true',
                ]
                return SimpleNamespace(stdout='\t'.join(fields) + '\n')
            if command[0] == 'python':
                return SimpleNamespace(stdout=json.dumps({'status': 'FAIL', 'tables': [], 'sequences': []}), returncode=2)
            return SimpleNamespace(stdout='')
        with patch('scripts.restore_postgres_from_b2.subprocess.run', side_effect=fake_run):
            with self.assertRaisesRegex(ValueError, 'post-restore publisher role/ACL audit failed'):
                run_restore(cfg)
        self.assertTrue(any(command[0] == 'pg_restore' and '--role=binance_publisher_migrator' in command for command in calls))
        self.assertEqual(calls[1][0], 'psql')
        self.assertEqual(calls[2][0], 'rclone')



class RestoreCompletionClaimRegressionTests(unittest.TestCase):
    def test_disposable_restore_does_not_claim_full_verification(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from scripts.restore_postgres_from_b2 import main
        output = io.StringIO()
        with patch("scripts.restore_postgres_from_b2.config_from_env", return_value=object()), \
             patch("scripts.restore_postgres_from_b2.run_restore", return_value="backup.dump.age"), \
             redirect_stdout(output):
            self.assertEqual(main(), 0)
        self.assertIn("Disposable PostgreSQL restore command completed", output.getvalue())
        self.assertIn("Full application, ownership, and ACL verification is still required", output.getvalue())
        self.assertNotIn("completed and verified", output.getvalue())


if __name__ == "__main__":
    unittest.main()
