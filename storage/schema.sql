-- ============================================================
--  AquaVigil — sema baze podataka (SQLite)
--
--  Nacela:
--   * Sve dinamicke tabele su vezane za run_id, pa vise pokretanja
--     simulacije zivi u istoj bazi bez mesanja podataka.
--   * Tabele zones i meters su staticke — opisuju samu mrezu.
--   * Tabela injected_faults je "prava istina": sadrzi kvarove koje
--     je scenario ubacio. Detektori joj NE pristupaju, koristi je
--     samo modul evaluation za merenje tacnosti.
--   * Sva vremena su virtuelna (simulaciona), u formatu
--     'YYYY-MM-DDTHH:MM', kao tekst — SQLite ih tako pravilno sortira.
--   * Slozena polja (recnici, liste) cuvaju se kao JSON tekst.
-- ============================================================

PRAGMA foreign_keys = ON;


-- ------------------------------------------------------------
--  1. POKRETANJA SIMULACIJE
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS runs (
    run_id        TEXT PRIMARY KEY,
    scenario      TEXT NOT NULL,
    label         TEXT DEFAULT '',
    seed          INTEGER NOT NULL DEFAULT 42,
    started_at    TEXT,
    finished_at   TEXT,
    sim_start     TEXT,
    sim_end       TEXT,
    step_minutes  INTEGER NOT NULL DEFAULT 15,
    status        TEXT NOT NULL DEFAULT 'created',
    config        TEXT DEFAULT '{}',      -- JSON: parametri pokretanja
    summary       TEXT DEFAULT '{}'       -- JSON: zbirni rezultati
);

CREATE INDEX IF NOT EXISTS ix_runs_scenario ON runs(scenario, started_at DESC);


-- ------------------------------------------------------------
--  2. STATICKI OPIS MREZE
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS zones (
    zone_id                TEXT PRIMARY KEY,
    name                   TEXT NOT NULL,
    inlet_node             TEXT NOT NULL,
    nominal_pressure_bar   REAL DEFAULT 3.5,
    target_pressure_bar    REAL DEFAULT 3.5,
    population             INTEGER DEFAULT 0,
    note                   TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS meters (
    meter_id             TEXT PRIMARY KEY,
    zone_id              TEXT NOT NULL,
    kind                 TEXT NOT NULL,
    node                 TEXT NOT NULL,        -- cvor u EPANET modelu
    latitude             REAL DEFAULT 0,
    longitude            REAL DEFAULT 0,
    address              TEXT DEFAULT '',
    installed_on         TEXT,
    link                 TEXT DEFAULT 'nb_iot',
    has_valve            INTEGER DEFAULT 1,
    has_quality_sensors  INTEGER DEFAULT 0,
    accuracy_class       TEXT DEFAULT 'R160',
    nominal_flow_lph     REAL DEFAULT 1600,
    household_size       INTEGER DEFAULT 3,
    tariff_id            TEXT DEFAULT 'T1',
    FOREIGN KEY (zone_id) REFERENCES zones(zone_id)
);

CREATE INDEX IF NOT EXISTS ix_meters_zone ON meters(zone_id);


-- ------------------------------------------------------------
--  3. MERENJA
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS readings (
    reading_id       TEXT PRIMARY KEY,
    run_id           TEXT NOT NULL,
    meter_id         TEXT NOT NULL,
    ts               TEXT NOT NULL,
    seq              INTEGER DEFAULT 0,
    volume_m3        REAL DEFAULT 0,        -- kumulativno stanje brojila
    flow_lph         REAL DEFAULT 0,
    interval_liters  REAL DEFAULT 0,
    pressure_bar     REAL,
    temperature_c    REAL,
    turbidity_ntu    REAL,
    reverse_flow     INTEGER DEFAULT 0,
    magnet_detected  INTEGER DEFAULT 0,
    tamper_switch    INTEGER DEFAULT 0,
    valve_state      TEXT DEFAULT 'open',
    battery_pct      REAL DEFAULT 100,
    battery_v        REAL DEFAULT 3.6,
    rssi_dbm         REAL DEFAULT -85,
    device_mode      TEXT DEFAULT 'normal',
    quality          TEXT DEFAULT 'good',
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

-- Najcesci upit u celom sistemu: "sva ocitavanja jednog brojila u vremenskom opsegu".
CREATE INDEX IF NOT EXISTS ix_readings_run_meter_ts ON readings(run_id, meter_id, ts);
CREATE INDEX IF NOT EXISTS ix_readings_run_ts       ON readings(run_id, ts);


CREATE TABLE IF NOT EXISTS device_state (
    run_id               TEXT NOT NULL,
    meter_id             TEXT NOT NULL,
    ts                   TEXT NOT NULL,
    mode                 TEXT DEFAULT 'normal',
    sample_interval_min  INTEGER DEFAULT 15,
    report_interval_min  INTEGER DEFAULT 360,
    battery_pct          REAL DEFAULT 100,
    battery_mah_used     REAL DEFAULT 0,
    packets_sent         INTEGER DEFAULT 0,
    packets_lost         INTEGER DEFAULT 0,
    valve_state          TEXT DEFAULT 'open',
    risk_score           REAL DEFAULT 0,
    last_seen            TEXT,
    PRIMARY KEY (run_id, meter_id, ts),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_state_run_ts ON device_state(run_id, ts);


CREATE TABLE IF NOT EXISTS zone_snapshots (
    run_id             TEXT NOT NULL,
    zone_id            TEXT NOT NULL,
    ts                 TEXT NOT NULL,
    inlet_m3           REAL DEFAULT 0,     -- izmereno na ulazu u zonu
    billed_m3          REAL DEFAULT 0,     -- zbir korisnickih brojila
    loss_m3            REAL DEFAULT 0,     -- razlika: voda koja se ne naplacuje
    loss_ratio         REAL DEFAULT 0,
    avg_pressure_bar   REAL DEFAULT 0,
    min_pressure_bar   REAL DEFAULT 0,
    max_pressure_bar   REAL DEFAULT 0,
    active_meters      INTEGER DEFAULT 0,
    silent_meters      INTEGER DEFAULT 0,
    PRIMARY KEY (run_id, zone_id, ts),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_zonesnap_run_ts ON zone_snapshots(run_id, ts);


-- ------------------------------------------------------------
--  4. PRAVA ISTINA — ubaceni kvarovi
--     Nedostupna detektorima. Sluzi iskljucivo za ocenu tacnosti.
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS injected_faults (
    fault_id     TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL,
    fault        TEXT NOT NULL,
    target_id    TEXT NOT NULL,
    start_ts     TEXT NOT NULL,
    end_ts       TEXT,
    magnitude    REAL DEFAULT 1,
    params       TEXT DEFAULT '{}',
    description  TEXT DEFAULT '',
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_faults_run ON injected_faults(run_id, target_id);


-- ------------------------------------------------------------
--  5. DOKAZI I ARBITRAZA
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS evidence (
    evidence_id   TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL,
    detector      TEXT NOT NULL,
    ts            TEXT NOT NULL,
    subject_id    TEXT NOT NULL,
    subject_kind  TEXT DEFAULT 'meter',
    masses        TEXT DEFAULT '{}',    -- JSON: Dempster-Shafer raspodela masa
    strength      REAL DEFAULT 0,
    features      TEXT DEFAULT '{}',    -- JSON: merene velicine, za objasnjenje
    note          TEXT DEFAULT '',
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_evidence_run_subject ON evidence(run_id, subject_id, ts);
CREATE INDEX IF NOT EXISTS ix_evidence_detector    ON evidence(run_id, detector, ts);


CREATE TABLE IF NOT EXISTS hypotheses (
    hypothesis_id  TEXT PRIMARY KEY,
    run_id         TEXT NOT NULL,
    ts             TEXT NOT NULL,
    subject_id     TEXT NOT NULL,
    subject_kind   TEXT DEFAULT 'meter',
    top_cause      TEXT NOT NULL,
    confidence     REAL DEFAULT 0,
    conflict       REAL DEFAULT 0,     -- mera neslaganja detektora
    margin         REAL DEFAULT 0,     -- razlika prva dva kandidata
    ranking        TEXT DEFAULT '[]',  -- JSON: cela rangirana lista
    evidence_ids   TEXT DEFAULT '[]',  -- JSON: koji dokazi su ucestvovali
    explanation    TEXT DEFAULT '[]',  -- JSON: citljivo obrazlozenje
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_hypo_run_subject ON hypotheses(run_id, subject_id, ts);
CREATE INDEX IF NOT EXISTS ix_hypo_run_cause   ON hypotheses(run_id, top_cause, ts);


-- ------------------------------------------------------------
--  6. ALARMI I KOMANDE
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alarms (
    alarm_id       TEXT PRIMARY KEY,
    run_id         TEXT NOT NULL,
    ts             TEXT NOT NULL,
    subject_id     TEXT NOT NULL,
    cause          TEXT NOT NULL,
    severity       TEXT DEFAULT 'medium',
    status         TEXT DEFAULT 'open',
    confidence     REAL DEFAULT 0,
    title          TEXT DEFAULT '',
    detail         TEXT DEFAULT '',
    hypothesis_id  TEXT,
    resolved_ts    TEXT,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_alarms_run_status ON alarms(run_id, status, ts);


CREATE TABLE IF NOT EXISTS commands (
    command_id     TEXT PRIMARY KEY,
    run_id         TEXT NOT NULL,
    ts             TEXT NOT NULL,
    target_id      TEXT NOT NULL,
    command        TEXT NOT NULL,
    params         TEXT DEFAULT '{}',
    status         TEXT DEFAULT 'pending',
    reason         TEXT DEFAULT '',      -- zasto je izdata: trag odlucivanja
    hypothesis_id  TEXT,
    executed_ts    TEXT,
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_commands_run_target ON commands(run_id, target_id, ts);


-- ------------------------------------------------------------
--  7. INTEGRITET ZAPISA (lanac heseva)
--     Svaki upis nosi hes prethodnog. Naknadna izmena bilo kog
--     reda prekida lanac i sistem to prijavljuje.
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS ledger (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL,
    ts          TEXT NOT NULL,
    entry_kind  TEXT NOT NULL,        -- 'reading', 'command', 'alarm'...
    ref_id      TEXT NOT NULL,
    payload_sha TEXT NOT NULL,        -- hes sadrzaja zapisa
    prev_sha    TEXT NOT NULL,        -- hes prethodne stavke u lancu
    chain_sha   TEXT NOT NULL,        -- hes(prev_sha + payload_sha)
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_ledger_run ON ledger(run_id, seq);


-- ------------------------------------------------------------
--  8. OBRACUN
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS billing (
    run_id          TEXT NOT NULL,
    meter_id        TEXT NOT NULL,
    period_start    TEXT NOT NULL,
    period_end      TEXT NOT NULL,
    consumed_m3     REAL DEFAULT 0,
    forecast_m3     REAL DEFAULT 0,
    amount_rsd      REAL DEFAULT 0,
    tariff_id       TEXT DEFAULT 'T1',
    anomaly_flag    INTEGER DEFAULT 0,   -- odstupanje od ocekivanog profila
    note            TEXT DEFAULT '',
    PRIMARY KEY (run_id, meter_id, period_start),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);


-- ------------------------------------------------------------
--  9. OCENA TACNOSTI SISTEMA
--     Popunjava modul evaluation poredjenjem hypotheses
--     sa injected_faults.
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS evaluation_metrics (
    run_id            TEXT NOT NULL,
    metric            TEXT NOT NULL,      -- 'accuracy', 'detection_delay_min'...
    scope             TEXT DEFAULT 'run', -- 'run' | tip uzroka | meter_id
    value             REAL,
    detail            TEXT DEFAULT '{}',  -- JSON
    PRIMARY KEY (run_id, metric, scope),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);


CREATE TABLE IF NOT EXISTS reports (
    report_id    TEXT PRIMARY KEY,
    run_id       TEXT,
    created_at   TEXT NOT NULL,
    kind         TEXT NOT NULL,          -- 'run', 'comparison', 'zone'
    title        TEXT DEFAULT '',
    path         TEXT DEFAULT '',        -- putanja do fajla u data/exports
    meta         TEXT DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS ix_reports_created ON reports(created_at DESC);


-- ------------------------------------------------------------
--  10. POGLEDI za brzi prikaz na dashboardu
-- ------------------------------------------------------------

DROP VIEW IF EXISTS v_run_overview;
CREATE VIEW v_run_overview AS
SELECT
    r.run_id,
    r.scenario,
    r.label,
    r.status,
    r.sim_start,
    r.sim_end,
    (SELECT COUNT(*) FROM readings   d WHERE d.run_id = r.run_id) AS readings_count,
    (SELECT COUNT(*) FROM evidence   e WHERE e.run_id = r.run_id) AS evidence_count,
    (SELECT COUNT(*) FROM hypotheses h WHERE h.run_id = r.run_id) AS hypotheses_count,
    (SELECT COUNT(*) FROM alarms     a WHERE a.run_id = r.run_id) AS alarms_count,
    (SELECT COUNT(*) FROM commands   c WHERE c.run_id = r.run_id) AS commands_count,
    (SELECT COUNT(*) FROM injected_faults f WHERE f.run_id = r.run_id) AS faults_count
FROM runs r;


DROP VIEW IF EXISTS v_meter_directory;
CREATE VIEW v_meter_directory AS
SELECT
    m.meter_id, m.zone_id, z.name AS zone_name, m.kind, m.node,
    m.latitude, m.longitude, m.address, m.household_size,
    m.has_valve, m.has_quality_sensors, m.link
FROM meters m
JOIN zones z ON z.zone_id = m.zone_id;


-- ------------------------------------------------------------
--  11. DIGITALNI BLIZANAC
--
--  Blizanac postoji samo u memoriji tokom simulacije. Da bi se
--  posle mogao prikazati uz stvarne podatke, njegovo nauceno
--  stanje se na kraju pokretanja upisuje ovde.
--
--  twin_profile — ocekivana potrosnja po satu i vrsti dana
--  twin_state   — zbirno stanje po mernom mestu
-- ------------------------------------------------------------

CREATE TABLE IF NOT EXISTS twin_profile (
    run_id             TEXT NOT NULL,
    meter_id           TEXT NOT NULL,
    hour               INTEGER NOT NULL,     -- 0-23
    weekend            INTEGER NOT NULL,     -- 0 radni dan, 1 vikend
    expected_liters_h  REAL DEFAULT 0,       -- ocekivana potrosnja u tom satu
    std_liters_h       REAL DEFAULT 0,       -- naucena rasprsenost
    PRIMARY KEY (run_id, meter_id, hour, weekend),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS twin_state (
    run_id              TEXT NOT NULL,
    meter_id            TEXT NOT NULL,
    expected_daily_l    REAL DEFAULT 0,
    night_baseline_lph  REAL DEFAULT 0,      -- uobicajeni nocni minimum
    night_std_lph       REAL DEFAULT 0,
    pressure_bar        REAL DEFAULT 0,
    temperature_c       REAL DEFAULT 0,
    daily_ratio         REAL DEFAULT 1,      -- odnos registrovano/ocekivano
    reference_ratio     REAL DEFAULT 1,      -- odnos iz perioda ucenja (osnova za drift)
    days_learned        INTEGER DEFAULT 0,
    observations        INTEGER DEFAULT 0,
    PRIMARY KEY (run_id, meter_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);
