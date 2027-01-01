# Watchfloor

Watchfloor counts each day's news stories about 16 conflict zones and 5 strategic topics, and shows which of them are
drawing more coverage than usual. It uses publicly available information only, and it measures what the press
reports, which can differ from what happened.

The live site is at [watchfloor.theintelligence.company](https://watchfloor.theintelligence.company/). The repository
keeps the project's working name, MORE CONTEXT.

![A table of conflict zones with each day's story count and how it compares with the zone's usual level](web/og-card.png)

The picture shows the counts for 27 December 2026.

## How it works

- **Sources.** GDELT's article and event files are the main source, and the only one that the attention counts use.
  Watchfloor also reads publishers' own feeds, Google News searches and public Telegram channels, for outlets that
  GDELT does not carry, such as Reuters, AP and AFP (`catalog/sources.json`).
- **Stories.** Reprints of one article are grouped into one story. Sites that are not news or only copy it are left out
  of the stories and story counts (`catalog/blocklist.json`). The country and violence counts still include them.
- **Measures.** Each zone's story count is compared with its own last 28 days. The site also shows each country's
  articles and reported violence, the relations between countries, and the tone of one country's press about another.
- **AI labels.** Gemini, on Vertex AI, labels up to 25 of a day's largest stories for one zone or topic. It does this
  when the count of stories raises an alarm or when a visitor asks for it. No other story is labelled.

The method is described in [`doctrine/method.md`](doctrine/method.md). A draft warning charter for Iran and the
Red Sea is in `catalog/indicators/`. No code reads it yet, and Watchfloor sets no warning levels today.

## How it is checked

- **Tests.** The unit tests run on every push and pull request.
- **Calibration study.** A [study of the scores](docs/method/2026-11-16-z-calibration.md) ran the scoring rules on
  simulated data with no events in it. The old rule gave a country a high score (z of 2.5 or more) on about 3% of those
  days, and the rule in use now does so on fewer than 0.4%. An AI session ran the study and read the sample of dropped
  listings, and no person has checked that sample.
- **Headline filter.** The filter that decides whether a story is about a zone was scored on
  [278 labelled stories](catalog/eval/README.md). In that test 82% of the stories it kept were on topic, and it kept 78%
  of the on-topic stories. Claude, an AI model, wrote both the filter's terms and the labels, so the result may be too
  high.
- **What has not been tested.** No study has compared the scores with a list of dated events, so the number of events
  that Watchfloor misses is unknown.

Built by The Intelligence Company. Not affiliated with any government.

## Run the reprint measurement

```
python -I run.py measure-reprints --hours 6
```

Downloads the last 6 hours of GDELT GKG files (English and translated streams), keeps articles that
match a zone or topic, groups them into stories, and writes a report to `data/reports/`.

## Tests

```
python -m unittest discover -s tests -t .
```

## Licence

Copyright © 2026 Thomas Brummer, The Intelligence Company. MORE CONTEXT's code is licensed under the GNU Affero General Public License
v3.0 (`LICENSE`). Third-party and shared files keep their own licences, and data keeps its sources'
terms; both are listed in `NOTICE`.

## AI assistance

The Intelligence Company builds and maintains this repository with AI coding agents (Anthropic's Claude Code).
Automated tests run on each pull request.
