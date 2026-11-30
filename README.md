# Tech Law Tracker

Tracks pending emerging-technology legislation in the U.S. Congress and surfaces court opinions that may matter if those bills are challenged.

For each bill it reports the title, the Congressional Research Service synopsis, the sponsor and cosponsors, the latest action, and a list of potentially relevant cases. It also flags what changed since the previous run.

## What it covers

Artificial intelligence, weapons systems and defense technology, intelligence and surveillance, cybersecurity and encryption, quantum, semiconductors and export controls, biotechnology, space, digital assets, and robotics and autonomous vehicles. Topics and search terms are defined in one block at the top of `techlaw_tracker.py` and are easy to change.

## How it works

1. **Find the bills.** The Congress.gov API has no keyword search, so the tool reads the title and CRS summary of every bill and joint resolution in the current Congress and keeps those that match the topic terms. Enacted bills are dropped.
2. **Rate relevance.** A bill is *primary focus* if the technology is in its title, *substantial* if its summary discusses the technology repeatedly (or the summary is short), and a *passing mention* otherwise. The report leads with the most relevant bills and says why each one matched.
3. **Pull the people.** Sponsor and cosponsors come from the bill record on Congress.gov.
4. **Find case law.** The tool searches CourtListener (Free Law Project) by topic and by the specific technologies the bills name, paired with constitutional doctrines such as the First and Fourth Amendments, due process, and preemption.
5. **Track changes.** Each run is compared with the last run from an earlier day: new bills, new cosponsors, and new actions are flagged.

## Output

In the `techlaw_output` folder:

- `report.html` - a readable report with search, topic filters, and a changes-only view
- `bills.csv` - the same data for Excel
- `bills.json` - the raw data

## Running it

Requires Python 3.8 or later. No other software is needed.

1. Get a free Congress.gov API key at https://api.congress.gov/sign-up/ and a free CourtListener API token from your profile at https://www.courtlistener.com/.
2. Create a file named `keys.txt` next to the script:

   ```
   CONGRESS_API_KEY=your_key
   COURTLISTENER_TOKEN=your_token
   ```

3. On Windows, double-click `Run Tracker.bat`. On any system, run `python3 techlaw_tracker.py`.

Useful options: `--max-bills 25` for a quick test, `--topics ai,weapons,intel` to narrow the scope, `--keyword "neural interface"` to track an extra term, `--skip-passing` to leave out passing mentions.

## Limits

- **Keyword matching is imperfect.** Expect some false positives and some misses. The relevance rating is a heuristic.
- **The cases are search leads, not legal research.** Nothing checks that a case is on point or still good law. A lawyer has to read and validate them.
- **"Pending" means not enacted.** Bills stalled in committee are included.
- **CourtListener's free tier allows 5 searches a minute, 50 an hour, and 125 a day.** The tool paces itself and saves finished searches; if it runs out, run it again later and it picks up where it left off.
- **New bills often have no CRS summary yet.** They are matched on title alone until one is published.

This tool is a research aid and does not provide legal advice.

## Credits

Built by Kevin with AI assistance (Claude). Data from the Congress.gov API (Library of Congress) and CourtListener (Free Law Project).
