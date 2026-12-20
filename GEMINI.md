# GEMINI.md - Conventions du Projet Personal Monetizer

## Architecture & Design
- **Langage** : Python 3.12+ avec typage statique (`typing`, Pydantic).
- **Moteur IA** : Exclusivement **Google Gemini API** (`google-genai`, `gemini-3.5-flash-lite` texte + Vision multimodale). Aucune dépendance Anthropic/Claude.
- **Style** : Code modulaire, propre, documenté (docstrings au format Google/Sphinx).
- **Sécurité** : Aucun secret en dur. Utilisation exclusive de variables d'environnement (`.env` en local, GitHub Secrets en CI/CD).
- **Gestion des données** : Suivi de l'historique et déduplication via `data/history.json`.

## Structure du Code
- `.agents/skills/` : Skills GitHub open-source installées (`last30days`, `humanizer`, `social`, `copywriting`, `ui-ux-pro-max`, `yfinance-data`, `company-valuation`, `earnings-recap`).
- `src/scrapers/` : Collecte multi-sources (Substack RSS, Reddit RSS, X, `last30days`).
- `src/processors/` : Curation, écriture storytelling humain, génération Chart.js, Fact-Checker (`yfinance`), Content Creator Critic (Gemini Vision).
- `src/publishers/` : Export brouillons & dashboard HTML, webhooks Discord/Telegram, publication X API v2 optionnelle.
- `src/utils/` : Configuration, logs, chargeur de skills, historique, rendu Playwright.
- `config/` : Configuration externe (sources, stratégie, prompts, templates Chart.js).
- `data/` : Stockage local (historique, brouillons).
