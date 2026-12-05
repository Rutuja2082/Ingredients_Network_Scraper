#!/usr/bin/env python3
"""
Challenge Objective 2 - IngredientsNetwork.com scraper
======================================================

Flow (follows the challenge PDF):
  Step 1  open https://www.ingredientsnetwork.com/
  Step 2  click the Search button (empty query)
  Step 3  wait for the result cards, walk every result page, collect each
          company link
  Step 4  open every company page and extract the 10 required fields
          -> saved to a TEMPORARY csv (temp_raw.csv) BEFORE any cleaning
  Step 5  clean the data
  Step 6  save the cleaned data to results.csv
  Then    print the answers to the 5 questions in the terminal.

Install (once):
    pip install playwright requests beautifulsoup4 lxml pandas
    playwright install chromium

Run:
    python ingredients_scraper.py                 # normal run
    python ingredients_scraper.py --headed        # watch the browser (good for debugging)
    python ingredients_scraper.py --limit 20      # test on 20 companies first
    python ingredients_scraper.py --source directory   # fallback: A-Z supplier directory

The script can be stopped and restarted: already scraped companies are
skipped (progress is kept in temp_raw.csv / company_links.csv).
"""

import argparse
import csv
import random
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import pandas as pd
import requests
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
BASE_URL = "https://www.ingredientsnetwork.com/"
TEMP_CSV = Path("temp_raw.csv")          # raw data, before cleaning
LINKS_CSV = Path("company_links.csv")    # company URLs found in the listing
FINAL_CSV = Path("results.csv")          # cleaned, final data

COLUMNS = [
    "Company Name", "Company Description", "Sales Markets",
    "Primary Business Activity", "Categories", "Events",
    "Address", "Email", "Telephone", "Website",
]
NOT_AVAILABLE = "Not available"          # used when the site shows nothing

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
COMPANY_URL_RE = re.compile(r"-comp\d+\.html$")   # e.g. /lipsa-comp301813.html
DELAY = (1.0, 2.0)                                # polite pause between requests


def pause():
    time.sleep(random.uniform(*DELAY))


# --------------------------------------------------------------------------
# Small HTML helpers
# --------------------------------------------------------------------------
def norm(text):
    """Collapse whitespace / zero-width characters."""
    text = (text or "").replace("\u200b", "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def decode_cfemail(hex_string):
    """Cloudflare hides e-mails as hex; first byte is the XOR key."""
    key = int(hex_string[:2], 16)
    return "".join(
        chr(int(hex_string[i:i + 2], 16) ^ key) for i in range(2, len(hex_string), 2)
    )


def find_heading(soup, matcher, tags=("h1", "h2", "h3", "h4", "h5")):
    """First heading whose text satisfies matcher(text_lowercase)."""
    for tag in soup.find_all(tags):
        if matcher(norm(tag.get_text()).lower()):
            yield tag


def nodes_until_heading(start, stop=("h1", "h2", "h3", "h4")):
    """Yield every node after `start` until the next heading in `stop`."""
    for node in start.next_elements:
        if any(parent is start for parent in node.parents):
            continue                      # the heading's own text is not content
        if isinstance(node, Tag) and node.name in stop:
            return
        yield node


def text_until_heading(start, stop=("h1", "h2", "h3", "h4")):
    parts = []
    for node in nodes_until_heading(start, stop):
        if isinstance(node, Comment) or not isinstance(node, NavigableString):
            continue
        if node.parent is not None and node.parent.name in ("script", "style"):
            continue
        parts.append(str(node))
    return norm(" ".join(parts))


# --------------------------------------------------------------------------
# Company page parser (Step 3 / Step 4 - extraction)
# --------------------------------------------------------------------------
def parse_company(html, url):
    """Return a dict with the 10 required columns for one company page."""
    soup = BeautifulSoup(html, "lxml")
    row = {c: "" for c in COLUMNS}

    # Company name
    h1 = soup.find("h1")
    row["Company Name"] = norm(h1.get_text()) if h1 else ""

    # Company description (heading "Company description", ends at "Quick facts")
    for h in find_heading(soup, lambda t: t == "company description"):
        row["Company Description"] = text_until_heading(h)
        break

    # Quick facts table: Sales markets / Primary business activity
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) < 2:
            continue
        label = norm(cells[0].get_text()).lower().rstrip(":")
        value = norm(cells[1].get_text())
        if label == "sales markets":
            row["Sales Markets"] = value
        elif label == "primary business activity":
            row["Primary Business Activity"] = value

    # Categories: the full "Categories affiliated with <company>" section
    # (the quick-facts cell only shows the first few).
    for h in find_heading(soup, lambda t: t.startswith("categories affiliated with")):
        seen, cats = set(), []
        for node in nodes_until_heading(h, stop=("h1", "h2", "h3")):
            if isinstance(node, Tag) and node.name == "a":
                name = norm(node.get_text())
                if name and name not in seen:
                    seen.add(name)
                    cats.append(name)
        row["Categories"] = " | ".join(cats)
        break

    # Events: "Upcoming events" section (event names are h3 inside it)
    for h in find_heading(soup, lambda t: t == "upcoming events"):
        row["Events"] = text_until_heading(h, stop=("h1", "h2"))
        break
    if not row["Events"]:
        for h in find_heading(soup, lambda t: t == "meet us at"):
            row["Events"] = text_until_heading(h, stop=("h1", "h2", "h3"))
            break

    # Contact block. The page has a blurred preview box AND a full block at the
    # bottom, so look at the LAST heading with real content.
    for label, col in (("address", "Address"), ("email", "Email"),
                       ("telephone", "Telephone"), ("website", "Website")):
        for h in reversed(list(find_heading(soup, lambda t, l=label: t == l,
                                            tags=("h3", "h4", "h5")))):
            value = contact_value(h, label)
            if value:
                row[col] = value
                break
    return row


def contact_value(heading, label):
    nodes = list(nodes_until_heading(heading))
    if label == "email":
        for n in nodes:
            if isinstance(n, Tag):
                href = n.get("href", "") or ""
                if href.startswith("mailto:"):
                    return href[7:].split("?")[0].strip()
                if "email-protection#" in href:
                    return decode_cfemail(href.split("#", 1)[1])
                if n.get("data-cfemail"):
                    return decode_cfemail(n["data-cfemail"])
        return ""
    if label == "telephone":
        for n in nodes:
            if isinstance(n, Tag) and (n.get("href", "") or "").startswith("tel:"):
                return norm(n.get_text()) or n["href"][4:]
        return text_until_heading(heading)
    if label == "website":
        for n in nodes:
            if isinstance(n, Tag) and n.name == "a":
                href = n.get("href", "") or ""
                if href.startswith("http") and "ingredientsnetwork.com" not in href:
                    return href.strip()
        return ""
    return text_until_heading(heading)       # address


# --------------------------------------------------------------------------
# Step 1-3: navigate, click Search, walk the result pages (Playwright)
# --------------------------------------------------------------------------
NEXT_SELECTORS = [
    # the results page has a "SHOW MORE RESULTS" button at the bottom
    r'a:text-matches("^\s*show more( results)?\s*$", "i")',
    r'button:text-matches("^\s*show more( results)?\s*$", "i")',
    r'a:text-matches("^\s*load more( results)?\s*$", "i")',
    'a[rel="next"]',
]


def accept_cookies(page):
    """Dismiss the cookie popup (it can cover the page and block clicks)."""
    for pattern in (r"^\s*Accept all\s*$", r"^\s*Accept\s*$", r"^\s*I agree\s*$"):
        try:
            btn = page.get_by_text(re.compile(pattern, re.I)).first
            if btn.is_visible(timeout=1500):
                btn.click(timeout=3000)
                time.sleep(0.5)
                return True
        except Exception:
            pass
    return False


def click_search(page):
    """Step 2: click the Search button with an empty query."""
    candidates = [
        'button:has-text("Search")', 'input[type="submit"][value*="Search" i]',
        '[role="button"]:has-text("Search")', 'button[aria-label*="search" i]',
    ]
    for sel in candidates:
        for loc in page.locator(sel).all():
            try:
                if loc.is_visible():
                    loc.click()
                    return True
            except Exception:
                continue
    return False


def page_company_links(page):
    """All unique company URLs (and names) currently visible on the page."""
    pairs = page.eval_on_selector_all(
        "a[href]", "els => els.map(e => [e.href, e.innerText])")
    found = {}
    for href, text in pairs:
        clean = href.split("#")[0].split("?")[0]
        if COMPANY_URL_RE.search(urlparse(clean).path):
            found.setdefault(clean, norm(text))
    return found


def go_next(page):
    """Click the next-page / load-more control.
    Returns a description of what was clicked, or None when there is none."""
    for sel in NEXT_SELECTORS:
        loc = page.locator(sel).first
        try:
            if not loc.is_visible(timeout=500):
                continue
            if loc.get_attribute("aria-disabled") == "true" or not loc.is_enabled():
                continue
            if "disabled" in (loc.get_attribute("class") or ""):
                continue
            desc = f"{sel} -> text={norm(loc.inner_text())[:30]!r} href={loc.get_attribute('href')!r}"
            loc.scroll_into_view_if_needed()
            loc.click()
            return desc
        except Exception:
            continue
    return None


def anchor_count(page):
    return page.evaluate("document.querySelectorAll('a[href]').length")


def dump_debug(page):
    """Save what the browser sees, so a failed run can be diagnosed."""
    page.screenshot(path="debug_after_search.png", full_page=True)
    Path("debug_page.html").write_text(page.content(), encoding="utf-8")
    body = norm(page.inner_text("body"))
    links = page.eval_on_selector_all("a[href]", "els => els.map(e => e.getAttribute('href'))")
    comp = [h for h in links if COMPANY_URL_RE.search(h.split("#")[0].split("?")[0])]
    info = [
        f"URL: {page.url}",
        f"Title: {page.title()}",
        f"Total links: {len(links)}, company-style links: {len(comp)}",
        f"First company-style links: {comp[:5]}",
        f"Frames: {[f.url for f in page.frames]}",
        "--- first 1500 chars of visible text ---",
        body[:1500],
    ]
    Path("debug_info.txt").write_text("\n".join(info), encoding="utf-8")
    print("\n".join(info[:5]))
    print("Saved debug_info.txt, debug_after_search.png, debug_page.html")


PANEL_JS = r"""() => {
  const panels = [...document.querySelectorAll('div,aside,section,form')].filter(e =>
      /Filter your search by/i.test(e.textContent) && /Certifications/.test(e.textContent));
  panels.sort((a, b) => a.textContent.length - b.textContent.length);
  return panels.length ? panels[0].textContent.replace(/\s+/g, ' ').trim() : '';
}"""

# Top-level categories of the two filter groups (same names as on the home page menu)
INGREDIENT_TOP = [
    "Additives incl. Flavourings & Colours", "Algae, Botanicals, Carotenoids, Flavonoids",
    "Bioactive Compounds - Other", "Carbohydrates, Sugars", "Cereals & Grains, Pulses",
    "Dairy Ingredients", "Dietary Fibres, Prebiotics", "Eggs & Egg Products", "Fats & Oils",
    "Fruit, Seeds, Nuts & Peanuts, Vegetables",
    "Fungi & Yeasts, Microorganisms & Probiotics, Mushrooms", "Herbs, Spices",
    "Ingredient Mixtures, Synbiotics", "Proteins, Enzymes, Amino Acids", "Syrups & Others",
    "Vitamins, Minerals",
]
FINISHED_TOP = ["Finished Food Categories", "Specialised Finished Products"]
PANEL = {}               # numbers read from the website's filter panel


def panel_number(text, label):
    """First 'label (123)' in the panel text (ignores 'Other <label> (n)')."""
    m = re.search(r"(?<!Other )" + re.escape(label) + r"\s*\((\d[\d,]*)\)", text)
    return int(m.group(1).replace(",", "")) if m else None


def parse_panel(text):
    """Turn the filter-panel text into the numbers we report."""
    ing = {n: panel_number(text, n) for n in INGREDIENT_TOP}
    fin = {n: panel_number(text, n) for n in FINISHED_TOP}
    return {
        "products": panel_number(text, "Products"),
        "suppliers": panel_number(text, "Suppliers"),
        "ingredients_top": ing, "finished_top": fin,
        "ingredients_sum": sum(v for v in ing.values() if v),
        "finished_sum": sum(v for v in fin.values() if v),
        "herbs_spices": panel_number(text, "Herbs, Spices"),
        "physical_formats": panel_number(text, "Physical Formats"),
        "cognitive": panel_number(text, "Cognitive & Mental Health"),
    }


def read_filter_panel(page):
    """Read the left-hand filter panel (all groups are in the page text even
    when collapsed) and keep the text in filter_panel.txt for checking."""
    try:
        text = page.evaluate(PANEL_JS)
    except Exception:
        text = ""
    Path("filter_panel.txt").write_text(text, encoding="utf-8")
    PANEL.clear()
    PANEL.update(parse_panel(text))
    print(f"  filter panel read: Products={PANEL['products']}, Suppliers={PANEL['suppliers']}")


def collect_links_from_search(page, max_pages):
    """Steps 1-3: open site, click Search, paginate through all cards."""
    page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_load_state("networkidle", timeout=60000)
    accept_cookies(page)
    if not click_search(page):
        raise RuntimeError("Could not find the Search button - run with --headed "
                           "and update click_search() selectors.")
    # Step 3: wait for the result cards (a visible link to a company page)
    cards_js = r"""() => [...document.querySelectorAll('a[href]')].some(
        a => /-comp\d+\.html/.test(a.getAttribute('href')) && a.offsetParent !== null)"""
    try:
        page.wait_for_load_state("networkidle", timeout=45000)
    except Exception:
        pass
    try:
        page.wait_for_function(cards_js, timeout=45000)
    except Exception:
        dump_debug(page)
        raise RuntimeError("No company cards found after Search - send me "
                           "debug_info.txt and debug_after_search.png")
    print("Results page loaded:", page.url)

    accept_cookies(page)
    read_filter_panel(page)
    all_links, stale = {}, 0
    for page_no in range(1, max_pages + 1):
        links = page_company_links(page)
        new = {u: n for u, n in links.items() if u not in all_links}
        all_links.update(new)
        if page_no <= 3 or page_no % 10 == 0:
            print(f"  click {page_no}: {len(links)} company cards on page, "
                  f"{len(new)} new (total {len(all_links)})")
        if page_no % 25 == 0:      # checkpoint, so a crash does not lose the list
            pd.DataFrame(list(all_links.items()), columns=["url", "name"]).to_csv(
                LINKS_CSV, index=False)

        before = anchor_count(page)
        clicked = go_next(page)
        if page_no <= 2:
            print(f"    next control: {clicked}")
        if not clicked:
            print("  'Show more results' button is gone - all results loaded")
            break
        # wait until the page really grew (new cards appended)
        grew = False
        for _ in range(30):
            time.sleep(0.5)
            if anchor_count(page) > before:
                grew = True
                break
        stale = 0 if grew else stale + 1
        if stale >= 3:
            print("  page stopped growing after 3 clicks - stopping")
            break
        pause()
    # final pass so cards loaded by the last click are not missed
    all_links.update({u: n for u, n in page_company_links(page).items()
                      if u not in all_links})
    return all_links


def collect_links_from_directory(session):
    """Fallback source: the public A-Z supplier directory (/company/a.html ...)."""
    all_links = {}
    start = session.get(urljoin(BASE_URL, "company/a.html"), headers=HEADERS, timeout=30)
    soup = BeautifulSoup(start.text, "lxml")
    index_pages = sorted({urljoin(BASE_URL, a["href"]) for a in soup.find_all("a", href=True)
                          if re.search(r"/company/[a-z0-9-]+\.html$", a["href"])})
    for url in index_pages:
        r = session.get(url, headers=HEADERS, timeout=30)
        if r.status_code != 200:
            continue
        for a in BeautifulSoup(r.text, "lxml").find_all("a", href=True):
            full = urljoin(BASE_URL, a["href"]).split("#")[0]
            if COMPANY_URL_RE.search(urlparse(full).path):
                all_links.setdefault(full, norm(a.get("title") or a.get_text()))
        print(f"  {url}: total {len(all_links)}")
        pause()
    return all_links


# --------------------------------------------------------------------------
# Step 4: visit each company page -> temporary csv
# --------------------------------------------------------------------------
def fetch_html(session, url, retries=3):
    for attempt in range(1, retries + 1):
        try:
            r = session.get(url, headers=HEADERS, timeout=30)
            if r.status_code == 200 and "<h1" in r.text:
                return r.text
        except requests.RequestException:
            pass
        time.sleep(2 * attempt)            # back-off before retrying
    return None


def scrape_companies(links, session, page, limit):
    done = set()
    if TEMP_CSV.exists():
        done = set(pd.read_csv(TEMP_CSV, dtype=str, keep_default_na=False)["Company URL"])
    todo = [u for u in links if u not in done]
    if limit:
        todo = todo[:limit]
    print(f"Scraping {len(todo)} company pages ({len(done)} already in {TEMP_CSV})")

    new_file = not TEMP_CSV.exists()
    with open(TEMP_CSV, "a", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=["Company URL"] + COLUMNS)
        if new_file:
            writer.writeheader()
        for i, url in enumerate(todo, 1):
            html = fetch_html(session, url)
            if html is None and page is not None:      # fall back to the browser
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_selector("h1", timeout=20000)
                    html = page.content()
                except Exception:
                    html = None
            if html is None:
                print(f"  [{i}/{len(todo)}] FAILED {url}")
                continue
            row = parse_company(html, url)
            row["Company URL"] = url
            writer.writerow(row)
            fh.flush()
            if i % 25 == 0 or i == len(todo):
                print(f"  [{i}/{len(todo)}] {row['Company Name']}")
            pause()


# --------------------------------------------------------------------------
# Step 5 / 6: cleaning and final csv
# --------------------------------------------------------------------------
BOILERPLATE = ["Book a meeting", "See our Exhibitor Profile", "See full Exhibitor List",
               "View all contact information"]


def clean_data():
    df = pd.read_csv(TEMP_CSV, dtype=str, keep_default_na=False)
    for col in COLUMNS:
        df[col] = df[col].map(norm)                       # trim / collapse whitespace
    for phrase in BOILERPLATE:                            # button labels, not content
        df["Events"] = df["Events"].str.replace(phrase, "", regex=False).map(norm)
    df["Email"] = df["Email"].str.lower()
    df = df[df["Company Name"] != ""]                     # a record needs a name
    df = df.drop_duplicates(subset="Company URL")         # same page scraped twice
    df = df.drop_duplicates(subset=COLUMNS)               # identical records
    missing = {c: int((df[c] == "").sum()) for c in COLUMNS}
    df[COLUMNS] = df[COLUMNS].replace("", NOT_AVAILABLE)  # never leave a blank cell
    df[COLUMNS].to_csv(FINAL_CSV, index=False, encoding="utf-8-sig")
    print(f"\nSaved {len(df)} cleaned records to {FINAL_CSV}")
    print("Cells that were empty on the site (now '%s'): %s" % (NOT_AVAILABLE, missing))
    return df


# --------------------------------------------------------------------------
# Answers to the 5 questions
# --------------------------------------------------------------------------
def count_companies(df, needle):
    """Companies (rows of the CSV) whose Categories column contains `needle`."""
    return int(df["Categories"].str.contains(needle, case=False, regex=False).sum())


def print_answers(df):
    herbs = count_companies(df, "Herbs, Spices")
    physical = count_companies(df, "Physical Formats")
    cognitive = count_companies(df, "Cognitive & Mental Health")
    print("\n" + "=" * 66)
    print(f"ANSWERS   ({len(df)} companies in results.csv)")
    print("=" * 66)
    print(f"(i)   Total ingredients:           {PANEL.get('ingredients_sum')}")
    print(f"(ii)  Total finished products:     {PANEL.get('finished_sum')}")
    print(f"(iii) Companies with Herbs, Spices:           {herbs}")
    print(f"(iv)  Companies with Physical Formats:        {physical}")
    print(f"(v)   Companies in Cognitive & Mental Health: {cognitive}")
    print("=" * 66)
    print("How these were calculated:")
    print("  (i)/(ii): sum of the top-level counts of the 'Ingredients' / 'Finished Products'")
    print("            filter groups on the Search results page. A product tagged in")
    print("            several categories is counted in each of them.")
    print("  (iii)-(v): companies in results.csv whose Categories contain that category.")
    print("Other numbers shown on the same filter panel (they count products AND companies):")
    print(f"  Type filter: Products={PANEL.get('products')}, Suppliers={PANEL.get('suppliers')}")
    print(f"  Herbs, Spices={PANEL.get('herbs_spices')}, Physical Formats="
          f"{PANEL.get('physical_formats')}, Cognitive & Mental Health={PANEL.get('cognitive')}")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--limit", type=int, default=0, help="only scrape N companies (testing)")
    ap.add_argument("--max-pages", type=int, default=2000)
    ap.add_argument("--source", choices=["search", "directory"], default="search")
    ap.add_argument("--reuse-links", action="store_true",
                    help="skip the listing step if company_links.csv already exists")
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright   # imported here so tests can skip it

    session = requests.Session()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        page = browser.new_context(user_agent=HEADERS["User-Agent"]).new_page()
        page.set_default_timeout(30000)

        # --- Steps 1-3: company links -----------------------------------
        if args.reuse_links and LINKS_CSV.exists():
            links = dict(pd.read_csv(LINKS_CSV, dtype=str, keep_default_na=False).values)
        elif args.source == "search":
            print("Collecting company cards via the Search button...")
            links = collect_links_from_search(page, args.max_pages)
        else:
            print("Collecting companies from the A-Z supplier directory...")
            links = collect_links_from_directory(session)
        pd.DataFrame(list(links.items()), columns=["url", "name"]).to_csv(LINKS_CSV, index=False)
        print(f"{len(links)} unique companies found")

        # --- Step 4: details -> temp csv ---------------------------------
        scrape_companies(links, session, page, args.limit)

        browser.close()

    # --- Steps 5-6 + answers ---------------------------------------------
    df = clean_data()
    print_answers(df)


if __name__ == "__main__":
    main()
