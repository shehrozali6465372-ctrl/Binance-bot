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
        self.assertIn('Fail closed unless restore environment protection is intact', workflow)
        self.assertIn('can_admins_bypass == false', workflow)
        self.assertIn('branch_policies[0].name == \"main\"', workflow)
        self.assertIn('actions/checkout@11d5960a326750d5838078e36cf38b85af677262', workflow)
        self.assertIn('postgresql-client-18', workflow)
        self.assertIn('B97B0AFCAA1A47F044F244A07FCC7D46ACCC4CF8', workflow)
        self.assertIn('/usr/lib/postgresql/18/bin', workflow)

    def test_restore_and_age_verification_require_prevent_self_review(self):
        for path in (
            '.github/workflows/manual-disposable-database-restore.yml',
            '.github/workflows/manual-verify-age-identity.yml',
            '.github/workflows/disposable-db-connection-acceptance.yml',
        ):
            with self.subTest(path=path):
                workflow = Path(path).read_text()
                self.assertIn('prevent_self_review == true', workflow)
                self.assertNotIn('prevent_self_review == false', workflow)

    def test_restore_and_age_verification_reject_additional_approvers(self):
        import json
        import subprocess

        for path in (
            '.github/workflows/manual-disposable-database-restore.yml',
            '.github/workflows/manual-verify-age-identity.yml',
            '.github/workflows/disposable-db-connection-acceptance.yml',
        ):
            with self.subTest(path=path):
                workflow = Path(path).read_text()
                self.assertIn('EXPECTED_REVIEWER: ${{ vars.BACKUP_RESTORE_EXPECTED_REVIEWER }}', workflow)
                self.assertNotIn('EXPECTED_REVIEWER: ${{ github.repository_owner }}', workflow)
                prefix = 'jq -e --arg owner "$EXPECTED_REVIEWER" \''
                self.assertIn(prefix, workflow)
                predicate = workflow.split(prefix, 1)[1].split("' <<<", 1)[0]
                self.assertIn('(.reviewers | length) == 1', predicate)
                self.assertIn('ascii_downcase', predicate)
                self.assertIn('($owner | ascii_downcase)', predicate)
                self.assertNotIn('any(', predicate)

                environment = {
                    'can_admins_bypass': False,
                    'protection_rules': [{
                        'type': 'required_reviewers',
                        'prevent_self_review': True,
                        'reviewers': [{'type': 'User', 'reviewer': {'login': 'trusted-backup-reviewer'}}],
                    }],
                    'deployment_branch_policy': {
                        'custom_branch_policies': True,
                        'protected_branches': False,
                    },
                }
                def evaluate(payload):
                    return subprocess.run(
                        ['jq', '-e', '--arg', 'owner', 'trusted-backup-reviewer', predicate],
                        input=json.dumps(payload), text=True, capture_output=True,
                    )

                self.assertEqual(evaluate(environment).returncode, 0)
                with_extra = json.loads(json.dumps(environment))
                with_extra['protection_rules'][0]['reviewers'].append(
                    {'reviewer': {'login': 'unintended-approver'}}
                )
                self.assertNotEqual(evaluate(with_extra).returncode, 0)
                owner_missing = json.loads(json.dumps(environment))
                owner_missing['protection_rules'][0]['reviewers'] = [
                    {'reviewer': {'login': 'unintended-approver'}}
                ]
                self.assertNotEqual(evaluate(owner_missing).returncode, 0)
                no_reviewers = json.loads(json.dumps(environment))
                no_reviewers['protection_rules'][0]['reviewers'] = []
                self.assertNotEqual(evaluate(no_reviewers).returncode, 0)
                missing_reviewers = json.loads(json.dumps(environment))
                del missing_reviewers['protection_rules'][0]['reviewers']
                self.assertNotEqual(evaluate(missing_reviewers).returncode, 0)
                team_reviewer = json.loads(json.dumps(environment))
                team_reviewer['protection_rules'][0]['reviewers'][0]['type'] = 'Team'
                self.assertNotEqual(evaluate(team_reviewer).returncode, 0)
                missing_reviewer_type = json.loads(json.dumps(environment))
                del missing_reviewer_type['protection_rules'][0]['reviewers'][0]['type']
                self.assertNotEqual(evaluate(missing_reviewer_type).returncode, 0)
                object_shaped_rules = json.loads(json.dumps(environment))
                object_shaped_rules['protection_rules'] = {
                    'unexpected': object_shaped_rules['protection_rules'][0]
                }
                self.assertNotEqual(evaluate(object_shaped_rules).returncode, 0)
                wrong_identity = json.loads(json.dumps(environment))
                wrong_identity['protection_rules'][0]['reviewers'][0]['reviewer']['login'] = 'binance-bot-owner'
                self.assertNotEqual(evaluate(wrong_identity).returncode, 0)

                import os
                guard_start = workflow.index('if [[ -z "${EXPECTED_REVIEWER//[[:space:]]/}" ]]; then')
                guard_end = workflow.index('api="https://api.github.com', guard_start)
                reviewer_guard = "set -euo pipefail\n" + workflow[guard_start:guard_end]

                def run_guard(expected_reviewer, github_actor):
                    env = os.environ.copy()
                    env['EXPECTED_REVIEWER'] = expected_reviewer
                    env['GITHUB_ACTOR'] = github_actor
                    return subprocess.run(
                        ['bash', '-c', reviewer_guard],
                        env=env, text=True, capture_output=True,
                    )

                self.assertNotEqual(run_guard('', 'shehrozali6465372-ctrl').returncode, 0)
                self.assertNotEqual(run_guard('trusted-backup-reviewer', 'trusted-backup-reviewer').returncode, 0)
                self.assertEqual(run_guard('trusted-backup-reviewer', 'shehrozali6465372-ctrl').returncode, 0)
                self_review_allowed = json.loads(json.dumps(environment))
                self_review_allowed['protection_rules'][0]['prevent_self_review'] = False
                self.assertNotEqual(evaluate(self_review_allowed).returncode, 0)
                admins_can_bypass = json.loads(json.dumps(environment))
                admins_can_bypass['can_admins_bypass'] = True
                self.assertNotEqual(evaluate(admins_can_bypass).returncode, 0)
                unrestricted_branch = json.loads(json.dumps(environment))
                unrestricted_branch['deployment_branch_policy']['custom_branch_policies'] = False
                self.assertNotEqual(evaluate(unrestricted_branch).returncode, 0)
                protected_branch_policy = json.loads(json.dumps(environment))
                protected_branch_policy['deployment_branch_policy']['protected_branches'] = True
                self.assertNotEqual(evaluate(protected_branch_policy).returncode, 0)

                self.assertIn(
                    "jq -e '.total_count == 1 and (.branch_policies | length) == 1 and .branch_policies[0].name == \"main\" and .branch_policies[0].type == \"branch\"'",
                    workflow,
                )

                branch_prefix = "jq -e '"
                self.assertIn(branch_prefix, workflow)
                branch_predicate = workflow.split(branch_prefix, 1)[1].split("' <<<", 1)[0]
                def evaluate_branch_policies(payload):
                    return subprocess.run(
                        ['jq', '-e', branch_predicate],
                        input=json.dumps(payload), text=True, capture_output=True,
                    )

                valid_policies = {
                    'total_count': 1,
                    'branch_policies': [{'name': 'main', 'type': 'branch'}],
                }
                self.assertEqual(evaluate_branch_policies(valid_policies).returncode, 0)
                extra_policy = json.loads(json.dumps(valid_policies))
                extra_policy['branch_policies'].append({'name': 'release/*', 'type': 'branch'})
                self.assertNotEqual(evaluate_branch_policies(extra_policy).returncode, 0)
                missing_policy_list = {'total_count': 1}
                self.assertNotEqual(evaluate_branch_policies(missing_policy_list).returncode, 0)
                empty_policy_list = {'total_count': 0, 'branch_policies': []}
                self.assertNotEqual(evaluate_branch_policies(empty_policy_list).returncode, 0)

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
        self.assertEqual([command[0] for command in calls], ['age-keygen', 'rclone', 'age', 'pg_restore', 'psql'])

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
        self.assertEqual([command[0] for command in calls], ['age-keygen', 'rclone', 'age', 'pg_restore', 'psql'])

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
        self.assertFalse(any(command[0] == 'pg_restore' and '--dbname' in command for command in calls))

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
        self.assertEqual([item[0][0] for item in calls], ['age-keygen', 'rclone', 'age', 'pg_restore', 'psql', 'pg_restore'])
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
        self.assertEqual([command[0] for command in calls], ['age-keygen','rclone','age','pg_restore','psql'])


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
        self.assertEqual([command[0] for command in calls], ['age-keygen','rclone','age','pg_restore','psql','pg_restore'])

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
        self.assertEqual([command[0] for command in calls], ['age-keygen','rclone','age','pg_restore','psql'])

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
