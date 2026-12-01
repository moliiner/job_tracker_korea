<p align="center">
  <img src="./assets/job_tracker_korea.png"
       width="180"
       height="180"
       style="border-radius: 50%; object-fit: cover; border: 2px solid #ddd;" />
</p>

<h1 align="center">
   <strong>🇰🇷 AI Job Tracker — South Korea</strong>
</h1>


<p align="center">
  An automated job tracking pipeline that collects, filters, evaluates, and ranks job offers using AI, with a focus on Data & AI roles in South Korea.
</p>


## 📌 Overview

This project is designed to:

* 🔎 Fetch job offers via official job-search APIs *(no scraping — see Legal approach)*
* 🧠 Evaluate each offer using an LLM (Claude)
* 📊 Score offers based on relevance to your CV
* 💸 Minimize API cost by evaluating only new offers
* 📬 Send daily Telegram summaries prioritizing **today's opportunities**
* 🗂 Persist historical data for tracking and analysis

---

## ⚙️ Architecture

```
project/

├── scraper/
│   └── jooble_connector.py      # Fetch + normalize job offers

├── model/
│   └── llm_judge.py             # LLM-based evaluation

├── agent/
│   ├── daily_pipeline.py        # Main orchestration pipeline
│   └── notifier.py              # Telegram notifications

├── db/
│   ├── migrations/              # Versioned SQL schema (001_init.sql, ...)
│   ├── database.py              # PostgreSQL access layer + migration runner
│   ├── skills.py                # Skill name normalization ("ReactJS" -> "React")
│   └── backfill_legacy.py       # One-off import of the pre-database history

├── data/
│   └── profile/                # Candidate CV

├── archived/                   # Previous ML-based version
│   ├── basic_scraper.py
│   ├── match_score.py
│   └── train_classifier.py

└── dashboard/
    └── app.py                  # Streamlit dashboard
```

---

## 🌐 Data Sources — Current & Planned

| Source         | Status      | Notes                                 |
| -------------- | ----------- | ------------------------------------- |
| **Jooble**     | ✅ Active  | Aggregator with Korea coverage        |
| **Careerjet**  | ⏸️ Disabled | Legacy API closed; v4 requires a fixed declared IP |
| **Work-Net**   | 🔜 Planned | Requires Korean identity verification |

---

## 🗄 Database (PostgreSQL)

All offers are stored in **PostgreSQL** (hosted on Neon), queryable with SQL and ready for BI tools (Tableau / Power BI).
The schema is versioned in `db/migrations/` and applied automatically at the start of each run.

| Table / view        | Content |
| ------------------- | ------- |
| `companies`         | One row per hiring company (deduplicated by normalized name) |
| `job_offers`        | One row per unique offer (`offer_id` = hash of company + title): role, seniority, English/Korean requirements, visa likelihood, match score, `first_seen` / `last_seen`, `notified_at` |
| `offer_sightings`   | Every day an offer was returned by a source (demand over time, offer lifetime) |
| `skills`, `offer_skills` | Canonical skill catalog and the skills each offer asks for (`in_my_cv` flag) |
| `v_offers`          | Flat offer view (company, latest link, skills array) |
| `v_skill_ranking`   | Most requested skills |
| `v_monthly_demand`  | New and active offers per month and role |
| `v_top_companies`   | Companies with most offers |
| `v_language_visa`   | % of offers open to English / low Korean / likely visa sponsorship |

Example query:

```sql
SELECT skill, offers, pct_of_offers, in_my_cv
FROM v_skill_ranking
LIMIT 10;
```

Data caveats: Jooble only returns a short description snippet (skill extraction is partial), and the sample depends on the search keywords — it measures *dev/data offers in Seoul returned by the tracked searches*, not the whole market. History before December 2026 was imported from the published daily snapshots (`evaluation_version = 1`, no skills).

---

## ⚖️ Legal Approach

All job data is sourced **exclusively via official APIs**.

No scraping is used.

This ensures:

* Compliance with platform Terms of Service
* Alignment with Korean legal precedents
* Long-term sustainability of the project

---

## 🔄 Pipeline Flow

### 1. Collect Offers

* Queries APIs (Jooble currently; Careerjet disabled)
* Filters Korea-based roles
* Records every offer and a daily sighting in PostgreSQL (no LLM cost)

### 2. Track Fresh Data

* Adds `date_tracked`
* Avoids unreliable external timestamps

### 3. Filter Offers

* Keeps dev / data / AI roles only (quick keyword filter)
* Skips offers already evaluated (checked in the database)

### 4. LLM Evaluation

Extracts structured signals:

* Role category
* All required skills + skills matching the CV
* Seniority, English / Korean requirements
* Visa sponsorship likelihood
* Foreigner-friendly signal
* Education fit
* Languages required

### 5. Scoring (Deterministic)

```
Match Score =
  Tech overlap           (max 25)
+ Visa likelihood        (max 25)
+ Role alignment         (max 15)
+ Location relevance     (max 10)
+ Salary                 (max 5)
+ Education fit          (max 10)
+ Language fit           (max 10)
```

### 6. Store Results

* Saved in PostgreSQL right after each evaluation (`job_offers`, `offer_skills`)
* Each offer has an `offer_id` and a `notified_at`, so it is evaluated and sent only once

### 7. Notify

* Daily Telegram alerts with **new offers only**
* Smart fallback messaging if needed

---

## 🧠 LLM Evaluation

* Uses **Claude (Anthropic API)**
* Strict JSON output parsing
* Robust error handling
* Deterministic scoring outside the LLM

---

## 💡 Cost Optimization

* ✅ Evaluates only **new offers**
* ✅ No duplicate LLM calls
* ✅ Filters irrelevant data early
* ✅ Uses **Claude Haiku 4.5** (cost-efficient)

---

## 📁 Data Fields

See **🗄 Database (PostgreSQL)** above and `db/migrations/001_init.sql` for the full schema.

---

## 🖥 Example Output

```
🔎 Evaluating 1/5
🏢 MinIO
💼 Site Reliability Engineer
🌍 South Korea

✅ Match: 72%
🛂 Visa: 65%
🧠 Strong data infrastructure + AI relevance
```

---

## 📬 Telegram Alerts

**Daily format:**

```
🟢 Company — Role
Link
Match: 75% | Visa: 60%
Reasoning...
```

Fallback cases:

* 🟠 No offers met threshold → show today's top 5
* No new offers → one-line "No new offers today"

---

## 📜 Project History

Earlier version (in `archived/`) used:

* Manual data collection
* Regex extraction
* Random Forest classifier

It was replaced due to **insufficient labeled data**, making ML ineffective.

LLMs removed the need for labeled datasets.

---

## 🧪 Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Environment variables

```env
DATABASE_URL=postgresql://user:password@host/neondb?sslmode=require
JOOBLE_API_KEY=your_key
ANTHROPIC_API_KEY=your_key
TELEGRAM_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id
```

### 3. Add your CV

```
data/profile/cv.txt
```

### 4. Run pipeline

```bash
python agent/daily_pipeline.py
```

### 5. Run dashboard

```bash
streamlit run dashboard/app.py
```

---

## 🎯 Target Use Case

* Data / AI professionals targeting **South Korea**
* Candidates needing **visa sponsorship**
* Automated job tracking with **zero manual repetition**

---

## 🔮 Future Improvements

* Additional APIs (Work-Net)
* Embedding-based matching
* Public dashboard deployment
* Real-time alerts
* Semantic deduplication

---

## ⚠️ Notes

* Jooble lacks strict country filtering → handled in code
* LLM outputs are probabilistic → scoring is deterministic
* Some fields may show `"N/D"` if unavailable

---

## 📄 License

Personal project — adapt as needed.

---

## 👤 Author

Built by **Javier Moliner Navarro**, as part of relocating to Seoul 🇰🇷 and optimizing the job search with an AI-driven tracking and evaluation pipeline.

---

## ⭐ Support

If you find this useful, consider giving the project a star ⭐


