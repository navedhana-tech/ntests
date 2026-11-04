#!/usr/bin/env python
"""
Exports a site's knowledge package from its memory, for other agents to read without a browser. run_learning_agent.py does
this after every visit; this is for a memory made before, or one a bench left in a temp folder.

    python export_knowledge.py ../learning_agent_workspace/practicesoftwaretesting.com
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

from run_learning_agent import WORKSPACE  # noqa: F401  # puts the package on the path

from browser_use.learning_agent.knowledge import export
from browser_use.learning_agent.learning_memory import LearningMemory


def main() -> int:
    parser = argparse.ArgumentParser(description="Export a site's knowledge package from its memory.")
    parser.add_argument('site_dir', help='The folder holding site_memory.db')
    parser.add_argument('--out', help='Where to write it (default: website_knowledge in site_dir)')
    args = parser.parse_args()
    site_dir = Path(args.site_dir)
    if not (site_dir / 'site_memory.db').exists():
        parser.error(f'no site_memory.db in {site_dir}')
    with sqlite3.connect(site_dir / 'site_memory.db') as db:
        websites = [row[0] for row in db.execute('SELECT DISTINCT website FROM runs')]
    for website in websites:
        memory = LearningMemory(site_dir, website, read_only=True)
        out = export(memory, Path(args.out or site_dir / 'website_knowledge') / (website if len(websites) > 1 else ''))
        memory.close()
        print(f'{website}: {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
