import sqlite3
from pathlib import Path

db_path = Path("../browser_use_data/knowledge/knowledge.db")
conn = sqlite3.connect(db_path)

tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
print("Tables:", tables)

print("\nWebsites:")
for row in conn.execute("SELECT id, origin, environment FROM websites").fetchall():
    print(" ", row)

print("\nPage States:")
for row in conn.execute("SELECT id, url_full, title, structural_hash FROM page_states").fetchall():
    print(f"  [{row[0][:8]}] URL: {row[1]} | Title: {row[2]} | Hash: {row[3][:12]}")

print("\nTransitions:")
for row in conn.execute("SELECT id, source_state_id, target_state_id, action_type, action_params_json, validation_status FROM action_transitions").fetchall():
    src = row[1][:8] if row[1] else "None"
    tgt = row[2][:8] if row[2] else "None"
    print(f"  [{row[0][:8]}] {src} -> {row[3]} -> {tgt} (Status: {row[5]}) params: {row[4][:50]}")

print("\nExploration Runs:")
for row in conn.execute("SELECT id, status, discovered_states_count, reused_transitions_count, start_time, end_time FROM exploration_runs").fetchall():
    print(" ", row)
