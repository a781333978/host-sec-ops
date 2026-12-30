CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS import_batches(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, check_date TEXT, files TEXT, file_hash TEXT,
  added INTEGER DEFAULT 0, updated INTEGER DEFAULT 0, removed INTEGER DEFAULT 0, backup TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS host_ledger(
  ip TEXT PRIMARY KEY, grp TEXT, first_date TEXT, last_check TEXT, status TEXT, last_online TEXT,
  off_streak INTEGER DEFAULT 0, off_total INTEGER DEFAULT 0, platform TEXT, hostname TEXT, os TEXT,
  offline_reason TEXT, owner TEXT, remark TEXT, offline_category TEXT);
CREATE TABLE IF NOT EXISTS host_ips(ip TEXT NOT NULL, host_ip TEXT NOT NULL, PRIMARY KEY(ip, host_ip));
CREATE INDEX IF NOT EXISTS ix_host_ips ON host_ips(host_ip);
-- before_json 是导入前的自动列；同日重导时先据此退回，再重算
CREATE TABLE IF NOT EXISTS host_weekly_state(
  check_date TEXT NOT NULL, ip TEXT NOT NULL, before_json TEXT, status TEXT, change TEXT, PRIMARY KEY(check_date, ip));
CREATE TABLE IF NOT EXISTS weekly_snapshots(
  check_date TEXT PRIMARY KEY, total INTEGER, online INTEGER, offline INTEGER, rate REAL, added INTEGER, gone INTEGER,
  new_offline INTEGER, recovered INTEGER, source TEXT, legacy INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS offline_traces(
  check_date TEXT NOT NULL, ip TEXT NOT NULL, grp TEXT, last_online TEXT, days INTEGER, kind TEXT, reason TEXT,
  PRIMARY KEY(check_date, ip));
CREATE TABLE IF NOT EXISTS archived_offline_hosts(
  scope TEXT NOT NULL, ip TEXT NOT NULL, archived_date TEXT, grp TEXT, reason TEXT, raw_json TEXT, PRIMARY KEY(scope, ip));
CREATE TABLE IF NOT EXISTS excluded_ips(ip TEXT PRIMARY KEY, note TEXT, source TEXT);

CREATE TABLE IF NOT EXISTS cloud_instances(
  instance_id TEXT PRIMARY KEY, ip TEXT, name TEXT, os TEXT, client_status TEXT, server_status TEXT,
  vpc TEXT, region TEXT, state TEXT, check_date TEXT, raw_json TEXT);
CREATE TABLE IF NOT EXISTS cloud_instance_ips(instance_id TEXT NOT NULL, ip TEXT NOT NULL, PRIMARY KEY(instance_id, ip));
CREATE INDEX IF NOT EXISTS ix_cloud_ips ON cloud_instance_ips(ip);
CREATE TABLE IF NOT EXISTS cloud_snapshots(
  check_date TEXT PRIMARY KEY, total INTEGER, online INTEGER, offline INTEGER, stopped INTEGER, abnormal INTEGER,
  added INTEGER, recovered INTEGER, source TEXT);
CREATE TABLE IF NOT EXISTS cloud_anomalies(
  ip TEXT PRIMARY KEY, hostname TEXT, os TEXT, kind TEXT, first_seen TEXT, last_seen TEXT, status TEXT,
  recovered_date TEXT, observed TEXT, origin TEXT, reason TEXT, owner TEXT, progress TEXT, remark TEXT);

CREATE TABLE IF NOT EXISTS migration_schedule(
  ip TEXT PRIMARY KEY, hostname TEXT, grp TEXT, batch TEXT, plan_done TEXT, business TEXT, owner TEXT, note TEXT,
  raw_json TEXT);
CREATE TABLE IF NOT EXISTS migration_progress(
  ip TEXT PRIMARY KEY, installed INTEGER DEFAULT 0, change TEXT, install_time TEXT, last_online TEXT, online_today TEXT,
  chk TEXT, migration_issue TEXT, progress TEXT, planned_date TEXT, notify_status TEXT,
  owner_override TEXT, business_override TEXT);
CREATE TABLE IF NOT EXISTS migration_history(
  check_date TEXT PRIMARY KEY, total INTEGER, installed INTEGER, pending INTEGER, rate REAL, new_installed INTEGER,
  extra INTEGER, installed_ips TEXT);
CREATE TABLE IF NOT EXISTS migration_extra_hosts(  -- 同一主显示IP 可能有多台，不去重
  ip TEXT, hostname TEXT, grp TEXT, os TEXT, install_time TEXT, last_online TEXT, month_online TEXT);
CREATE TABLE IF NOT EXISTS migration_plan_sheets(sheet TEXT, row_no INTEGER, row_json TEXT, PRIMARY KEY(sheet, row_no));

CREATE TABLE IF NOT EXISTS cmdb_assets(
  id INTEGER PRIMARY KEY AUTOINCREMENT, asset_type TEXT NOT NULL, asset_key TEXT NOT NULL, name TEXT, primary_ip TEXT,
  oob_ip TEXT, all_ips TEXT, zone TEXT, site_or_cloud TEXT, business_name TEXT, app_owner TEXT, dev_owner TEXT, dept TEXT,
  priority TEXT, os_version TEXT, device_type TEXT, asset_status TEXT, status_raw TEXT, reboot_window TEXT,
  raw_json TEXT NOT NULL, row_order INTEGER, missing_since TEXT, updated_at TEXT, remark TEXT,
  UNIQUE(asset_type, asset_key));
CREATE TABLE IF NOT EXISTS cmdb_asset_ips(asset_id INTEGER NOT NULL, ip TEXT NOT NULL, role TEXT, PRIMARY KEY(asset_id, ip));
CREATE INDEX IF NOT EXISTS ix_cmdb_ips ON cmdb_asset_ips(ip);
CREATE TABLE IF NOT EXISTS cmdb_summary(row_no INTEGER PRIMARY KEY, row_json TEXT);
CREATE TABLE IF NOT EXISTS cmdb_change_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER, asset_id INTEGER, asset_type TEXT, name TEXT, ip TEXT,
  action TEXT, field TEXT, old_value TEXT, new_value TEXT, created_at TEXT);
