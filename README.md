# Board Game MetaShopper

This project implements a metashopping agent that searches multiple storefronts, extracts product names, links, availability, and prices, normalizes those results, and ranks matching products by price. This shopper is linked to work for boardgames storefronts. 

The live mode scrapes configured storefront search/product pages from:
- Game Nerdz
- Miniature Market
- Game On Games
- Board Game Barrister
- Cardhaus
- Noble Knight

By default, this respects `robots.txt` courtesy, but can be overridden by `--ignore-robots` as a proof of concept. 

## Run

Live storefront scraping:

```bash
python3 metashopper.py azul
python3 metashopper.py wingspan --limit 5
```

Robots.txt override for controlled experiments:

```bash
python3 metashopper.py azul --ignore-robots
```

Offline fixture mode:

```bash
python3 metashopper.py azul --offline
python3 metashopper.py --eval evaluation_queries.tsv --offline
```

## What It Does

- Reads storefront definitions from `stores.json`.
- Visits each store's search page for the query.
- Checks each site's `robots.txt` before fetching live search or product pages.
- Extracts candidate product links from the search result page.
- Falls back to configured direct product URL patterns when a store renders search results through JavaScript or blocks direct search URLs.
- Visits product pages and extracts price/title/availability using JSON-LD first, then metadata/HTML text fallbacks.
- Filters expansion/accessory results with cosine title similarity.
- Handles used/new condition pricing by selecting the lowest explicit offer price found on a product page.
- Ranks comparable products by price.
- Caches live HTML in `.cache/` to avoid repeatedly hitting storefronts during development.

## Evaluation

The offline evaluation uses local product-page fixtures in `data/fixtures/` for seven queries: `azul`, `wingspan`, `catan`, `terraforming mars`, `ticket to ride`, `root`, and `dune imperium`.

```bash
python3 metashopper.py --eval evaluation_queries.tsv --offline
```

It reports top-result accuracy and mean absolute price error.
