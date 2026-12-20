"""
Local test script for verification of ingestion scrapers.
"""

import argparse
import sys
import os

# Add root directory to sys.path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.scrapers.substack import scrape_substack
from src.scrapers.reddit import scrape_reddit
from src.utils.db import load_history, save_history

def main():
    parser = argparse.ArgumentParser(description="Test ingestion scrapers for Personal Monetizer.")
    parser.add_argument("--save-history", action="store_true", help="Save processed posts to data/history.json")
    args = parser.parse_args()

    print("=== Lancement de la veille (Scrapers) ===")
    
    history = load_history()
    print(f"Historique actuel : {len(history)} éléments enregistrés.")

    print("\n--- Scraping Substack RSS ---")
    substack_posts = scrape_substack()
    print(f"Total Substack récupérés : {len(substack_posts)}")

    print("\n--- Scraping Reddit JSON ---")
    reddit_posts = scrape_reddit()
    print(f"Total Reddit récupérés : {len(reddit_posts)}")

    all_posts = substack_posts + reddit_posts
    new_posts = [p for p in all_posts if p.id not in history]
    print(f"\nTotal combiné : {len(all_posts)} posts ({len(new_posts)} nouveaux, {len(all_posts) - len(new_posts)} déjà dans l'historique)")

    print("\n=== Aperçu des 5 premiers Substack ===")
    for i, p in enumerate(substack_posts[:5], 1):
        print(f"{i}. [{p.author_or_subreddit}] {p.title}")
        print(f"   URL: {p.url}")
        print(f"   Date: {p.published_at}")
        print(f"   Extrait: {p.content[:150]}...\n")

    print("=== Aperçu des 5 premiers Reddit ===")
    for i, p in enumerate(reddit_posts[:5], 1):
        print(f"{i}. [{p.author_or_subreddit}] (Score: {p.score}) {p.title}")
        print(f"   URL: {p.url}")
        print(f"   Date: {p.published_at}")
        print(f"   Extrait: {p.content[:150]}...\n")

    if args.save_history:
        processed_ids = history.union({p.id for p in all_posts})
        save_history(processed_ids)
        print(f"Historique sauvegardé. Total enregistrés : {len(processed_ids)}")
    else:
        print("Mode test : l'historique n'a pas été modifié (utilisez --save-history pour l'enregistrer).")

if __name__ == "__main__":
    main()
