# Challenge Objective 2 - IngredientsNetwork.com Scraper

A Python web scraper that extracts company data from
[ingredientsnetwork.com](https://www.ingredientsnetwork.com/), cleans it, and saves it to a CSV file.

**Google Colab notebook:** https://colab.research.google.com/drive/1lzVUZWAwPxnH74nli4swISRj6-QH04Oj?usp=sharing

## Files

| File | Description |
|---|---|
| `final.py` | The scraper (Playwright + Requests + BeautifulSoup + pandas) |
| `temp_raw.csv` | Raw data saved **before** cleaning (created by the script) |
| `results.csv` | Final cleaned data (created by the script) |
| `company_links.csv` | Company page URLs found in the search results (created by the script) |
| `filter_panel.txt` | Text of the website's filter panel, kept to verify the counts (created by the script) |

## How it works (follows the challenge steps)

1. **Navigate** to `https://www.ingredientsnetwork.com/` with Playwright.
2. **Click the Search button** (empty query). The cookie popup is accepted first.
3. **Wait and extract.** The script waits for the company cards, then clicks
   **"Show more results"** until the button disappears, collecting every company link
   (243 companies). Only company cards are used, because the required fields belong to companies;
   news and product cards are skipped.
4. **Visit each company page** and extract the 10 required fields. The raw data is saved to
   `temp_raw.csv` before any cleaning.
5. **Clean** the data (see below).
6. **Save** the cleaned data to `results.csv`.
7. **Print the answers** to the five questions in the terminal.

### Columns in `results.csv`

`Company Name`, `Company Description`, `Sales Markets`, `Primary Business Activity`,
`Categories`, `Events`, `Address`, `Email`, `Telephone`, `Website`

- **Categories** come from the full "Categories affiliated with ..." section of each company page,
  joined with ` | `.
- **Events** is the text of the "Upcoming events" section (or "Meet us at" if there is none).
- **Email** is hidden on the site by Cloudflare protection; the script decodes it.

### Data cleaning rules

The challenge PDF does not list detailed cleaning rules, so these were applied:

- Trim whitespace and collapse line breaks; remove zero-width characters.
- Remove button labels that are not content (for example "Book a meeting").
- Lowercase e-mail addresses.
- Remove rows without a company name, and remove duplicate rows (by company URL and by full row).
- If the website shows nothing for a field, the cell contains **`Not available`**
  instead of being left blank. No value is invented.

### Robustness

- Explicit waits for the results page and for new cards after each click (no fixed sleeps only).
- Retries with back-off for company pages, with a browser fallback if a page request fails.
- A 1-2 second pause between requests to be polite to the website.
- Resumable: companies already in `temp_raw.csv` are skipped if the script is run again.

## Answers

Printed at the end of the script run.

| # | Question | Answer | How it was calculated |
|---|---|---|---|
| i | Total ingredients | **4362** | Sum of the top-level counts in the "Ingredients" filter group on the Search results page |
| ii | Total finished products | **1110** | Sum of the top-level counts in the "Finished Products" filter group (402 + 708) |
| iii | Companies with Herbs, Spices | **24** | Companies in `results.csv` whose Categories contain "Herbs, Spices" |
| iv | Companies with Physical (delivery) Formats | **62** | Companies whose Categories contain "Physical Formats" |
| v | Companies in Cognitive & Mental Health | **62** | Companies whose Categories contain "Cognitive & Mental Health" |

Notes on the numbers:

- The website's filter panel counts products as well as companies, so it is not used for
  questions iii-v (for example, Physical Formats shows 463 there, which is more than the 243 companies).
- For (i) and (ii), a product tagged in several categories is counted once in each category.
  The Type filter on the same page shows Products = 4001 and Suppliers = 243.

## How to run locally

Requires Python 3.10+.

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
python -m pip install pandas playwright requests beautifulsoup4 lxml
python -m playwright install chromium

python final.py
```

Useful options:

| Option | Meaning |
|---|---|
| `--headed` | Show the browser window |
| `--limit 20` | Scrape only 20 companies (for testing) |
| `--max-pages 5` | Click "Show more results" at most 5 times (for testing) |
| `--source directory` | Fallback: collect companies from the public A-Z supplier directory |
| `--reuse-links` | Reuse `company_links.csv` and skip the search step |

A full run takes about 10-15 minutes.

## Notes and limitations

- Some companies do not publish every field (for example telephone or website), so those cells
  show `Not available`.
- The site's robots rules may restrict automated access to its search results page. The challenge
  asks for the Search button to be used; requests are slowed down on purpose.
- Website layouts can change; if they do, the selectors in `final.py` may need updating.
