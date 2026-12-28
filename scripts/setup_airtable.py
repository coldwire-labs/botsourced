#!/usr/bin/env python3
"""Create the Botsourced Entries table in Airtable. One-time setup, standard library only."""
import getpass, json, sys, urllib.error, urllib.request

DEFAULT_BASE_ID = ""  # enter your base ID when prompted
ISO_DATE = {"dateFormat": {"name": "iso"}}
FIELDS = [
    {"name": "Company", "type": "singleLineText"},
    {"name": "Scope", "type": "singleSelect", "options": {"choices": [
        {"name": "US"}, {"name": "Worldwide"}, {"name": "Outside US"}]}},
    {"name": "Layoff Announced", "type": "date", "options": ISO_DATE},
    {"name": "Layoff Date", "type": "date", "options": ISO_DATE},
    {"name": "Employees Cut", "type": "number", "options": {"precision": 0}},
    {"name": "Employees Cut Limit", "type": "singleSelect", "options": {"choices": [
        {"name": "up to"}, {"name": "less than"}]}},
    {"name": "% of Workforce", "type": "percent", "options": {"precision": 1}},
    {"name": "% of Workforce Limit", "type": "singleSelect", "options": {"choices": [
        {"name": "up to"}, {"name": "less than"}]}},
    {"name": "Layoff URL", "type": "url"},
    {"name": "Layoff Source", "type": "singleSelect", "options": {"choices": [
        {"name": "SEC 8-K"}, {"name": "WARN notice"}, {"name": "Company statement"}, {"name": "News"},
        {"name": "SEC 6-K"}]}},
    {"name": "AI Link", "type": "singleSelect", "options": {"choices": [
        {"name": "AI cited"}, {"name": "AI in context"}]}},
    {"name": "AI Quote", "type": "multilineText"},
    {"name": "AI Speaker", "type": "singleLineText"},
    {"name": "AI Statement Date", "type": "date", "options": ISO_DATE},
    {"name": "AI Statement URL", "type": "url"},
    {"name": "Statement Quote", "type": "multilineText"},
    {"name": "Speaker", "type": "singleLineText"},
    {"name": "Statement Date", "type": "date", "options": ISO_DATE},
    {"name": "Statement URL", "type": "url"},
    {"name": "Status", "type": "singleSelect", "options": {"choices": [
        {"name": "Pending"}, {"name": "Approved"}, {"name": "Rejected"}]}},
    {"name": "Candidate ID", "type": "singleLineText"},
    {"name": "Confidence", "type": "number", "options": {"precision": 2}},
    {"name": "Reviewer Notes", "type": "multilineText"},
]

def main():
    base_id = input(f"Base ID [{DEFAULT_BASE_ID}]: ").strip() or DEFAULT_BASE_ID
    token = getpass.getpass("Personal access token (hidden): ").strip()
    if not token.startswith("pat"):
        print("That doesn't look like a personal access token."); return 1
    req = urllib.request.Request(
        f"https://api.airtable.com/v0/meta/bases/{base_id}/tables",
        data=json.dumps({"name": "Entries", "fields": FIELDS}).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            result = json.load(r)
    except urllib.error.HTTPError as e:
        print(f"Airtable refused (HTTP {e.code}): {e.read().decode(errors='replace')}"); return 1
    print(f"Created table '{result['name']}' with {len(result['fields'])} fields.")
    print("Now add field 'Gap (weeks)', type Formula: "
          "IF({Statement Date}, DATETIME_DIFF({Layoff Announced}, {Statement Date}, 'weeks'), BLANK())")
    return 0

sys.exit(main())
