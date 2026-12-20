# Personal Monetizer

Studio de contenu finance automatisé : veille des sujets qui percent aux US, rédaction de posts X et d'articles de newsletter par Claude, charts soignés, **validation humaine par pull request**, publication programmée sur X et sur une newsletter payante.

```
 Veille ──► Sélection ──► Recherche + rédaction ──► Charts ──► PR de validation ──► Publication
 RSS/Substack  Claude classe   Claude + web search       matplotlib   tu merges = OK     X API + Ghost
 Hacker News   les sujets      synthèse sourcée          charte fixe  tu fermes = non    créneaux US
 last30days    (score 0-100)   checks conformité                                          stats ► boucle
 X (option)
 Marchés (movers)
```

Tout tourne dans **GitHub Actions**. Le repo est la base de données : chaque signal, idée, brouillon et publication est un fichier JSON versionné. L'**interface de contrôle** (`web/`) pilote le tout depuis un navigateur ou un téléphone.

## Ce qui tourne tout seul

| Workflow | Quand | Ce qu'il fait |
|---|---|---|
| `daily.yml` | chaque jour 11:00 UTC (12:00 Paris) | veille → 8 idées → 3 brouillons (+1 article un jour sur deux) → PR « Daily drafts » |
| `breaking.yml` | 4 fois par séance US, en semaine | scan rapide, ouvre une PR « BREAKING » seulement si une idée dépasse 85/100 |
| `draft.yml` | à la demande (interface) | rédige une idée ou un sujet libre |
| `publish.yml` | toutes les 30 min, 12:00-02:00 UTC | donne un créneau aux brouillons validés, publie ceux qui sont dus |
| `stats.yml` | chaque nuit | récupère vues/likes/reposts, réinjectés dans la sélection du lendemain |
| `tests.yml` | à chaque modif de code | tests |

**Valider** = merger la PR (ou « Approve all » dans l'interface). **Modifier** = éditer `draft.md` dans la PR ou dans l'interface. **Refuser** = fermer la PR ou retirer un brouillon.

## Mise en route (30 à 45 minutes)

1. **Récupérer le code** : dans ton dossier `Documents/github/personal-monetizer`, fais `git pull`.
2. **Autoriser les Actions à ouvrir des PR** : repo → Settings → Actions → General → Workflow permissions → cocher *Read and write permissions* et *Allow GitHub Actions to create and approve pull requests*.
3. **Clé Claude** : crée une clé sur [console.anthropic.com](https://console.anthropic.com) et ajoute-la en secret `ANTHROPIC_API_KEY` (Settings → Secrets and variables → Actions).
4. **Compte X développeur** sur [developer.x.com](https://developer.x.com) : crée une app avec les droits *Read and write*, puis ajoute les secrets `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET` (publication) et `X_BEARER_TOKEN` (lecture et stats). Le pay-per-use se recharge en crédits.
5. **Newsletter (recommandé : Ghost)** : Ghost gère nativement les abonnements payants via Stripe et a une vraie API de publication. Ghost(Pro) ou auto-hébergé. Crée une *Custom integration* et ajoute `GHOST_URL`, `GHOST_ADMIN_API_KEY`, et `GHOST_NEWSLETTER_SLUG` pour l'envoi par mail. Sans Ghost, mets `newsletter.platform: markdown_export` dans `config/brand.yaml` : chaque article est exporté en Markdown prêt à coller dans Substack ou Beehiiv.
6. **Personnaliser** `config/brand.yaml` (nom, handle, ton, piliers) et `config/sources.yaml` (flux, watchlist).
7. **Tester sans publier** : Actions → *Daily pipeline* → *Run workflow*. Une PR apparaît en 5 à 10 minutes.
8. **Activer la publication** quand tu es satisfait : Settings → Secrets and variables → Actions → onglet *Variables* → `PUBLISHING_ENABLED` = `true`. Tant que cette variable n'est pas à `true`, `publish.yml` tourne à blanc (dry run). Attention : les brouillons déjà validés dont le créneau est passé partiront au premier run.

## Interface de contrôle

Accueil (PR à valider, file de publication, échecs, dépenses, runs), Idées (brainstorm avec Claude, « Draft it » sur une idée, sujet libre), Revue (édition des posts, compteur de caractères, checks, approuver/refuser), Historique (stats par post), Réglages (édition des YAML, commit direct).

**En local** :
```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env    # remplis au moins ANTHROPIC_API_KEY
set -a; source .env; set +a
uvicorn web.app:app --reload        # http://127.0.0.1:8000
```
Sans `GITHUB_TOKEN`, l'interface travaille sur le dossier local. Avec `GITHUB_TOKEN` + `GITHUB_REPOSITORY`, elle pilote le repo GitHub (PR, workflows, fichiers).

**En ligne, sur ton téléphone** : déploie le `Dockerfile` sur Render, Fly.io ou Railway (offre gratuite ou ~5 $/mois) avec les variables :
- `APP_PASSWORD` (obligatoire en ligne), `APP_SECRET` (chaîne aléatoire)
- `GITHUB_TOKEN` : *fine-grained token* limité à ce repo, permissions Contents, Pull requests et Actions en *Read and write*
- `GITHUB_REPOSITORY=blazzer42/personal-monetizer`, `ANTHROPIC_API_KEY` (pour le brainstorm)

Puis sur le téléphone : ouvrir l'URL → *Ajouter à l'écran d'accueil*. L'interface s'installe comme une app (PWA).

## Commandes

```bash
pm ingest [--only rss,hackernews]   # collecte des signaux
pm curate                           # classement en idées
pm draft [--idea-id ID | --topic "..." --fmt thread]
pm schedule                         # créneaux pour les brouillons validés
pm publish [--dry-run] [--draft-id ID]
pm stats | pm budget | pm check ID | pm render ID
```

## Coûts estimés (décembre 2026, à vérifier)

| Poste | Prix | Estimation mensuelle |
|---|---|---|
| X API, publication | 0,015 $ par post (0,20 $ avec un lien) | ~2-4 $ pour 4 posts/jour |
| X API, lecture | 0,005 $ par post lu, 0,001 $ pour nos propres posts | 0-15 $ selon `x.enabled` |
| Claude Opus 5.5 | 4 $ / 20 $ par million de tokens + ~0,01 $ par recherche web | ~15-35 $ |
| GitHub Actions | 2 000 min/mois gratuites sur repo privé | ~1 200-1 500 min utilisées |
| Ghost(Pro) | selon l'offre | à partir de ~9-15 $ |

Des plafonds durs sont dans `config/pipeline.yaml` (`budget`) : au-delà, les appels payants s'arrêtent. Le suivi est dans `content/analytics/spend.json` et sur l'accueil de l'interface.

## Règles et risques (à lire)

- **Synthèse, pas copie** : le prompt interdit de reprendre plus de 10 mots d'affilée et impose de créditer (« via @auteur »). Les sources sont listées dans chaque PR. Relis quand même.
- **Pas de conseil en investissement personnalisé** (AMF en France, SEC aux US) : le contrôle automatique repère « you should buy », « guaranteed », etc. Le disclaimer est dans `brand.yaml` : mets-le aussi en bio X et en pied de newsletter.
- **Chiffres** : chaque chiffre absent des notes de recherche est signalé dans la PR (« Numbers to double-check »). Une erreur de chiffre coûte cher en crédibilité finance.
- **Règles d'automatisation X** : pas de posts en double, pas de réponses automatiques en masse, pas de détournement de tendances. Active le label « compte automatisé » dans les réglages du compte X.
- **Reddit** : via last30days, uniquement pour repérer des sujets (titres, engagement), jamais pour republier. L'API Reddit exige un accord pour un usage commercial et l'accès public sans accord se ferme en mars 2027 : si ça casse, désactive `last30days` ou retire `reddit` de sa liste `search`.
- **Données de prix** : `yfinance` passe par Yahoo Finance de façon non officielle. Pour un usage commercial durable, branche un fournisseur payant dans `pm/data.py`. FRED est officiel et gratuit.
- **Abonnements X** : les Creator Subscriptions demandent environ 2 000 abonnés vérifiés et 5 M d'impressions sur 3 mois. La newsletter payante est le revenu réaliste au début, X sert d'acquisition.

## Structure

```
config/          brand.yaml (voix, disclaimer), sources.yaml (veille), pipeline.yaml (modèles, créneaux, budget)
content/         signals/ ideas/ drafts/<id>/{draft.json,draft.md,chart-*.png} analytics/
pm/ingest/       rss, hackernews, last30days, x_search, market (movers)
pm/curate.py     sélection + brainstorm      pm/write.py      recherche + rédaction
pm/visuals/      charts (palette validée daltonisme, 1600x900)
pm/compliance.py checks                      pm/publish/      X (v2 + upload média), Ghost / export
web/             interface FastAPI + PWA     .github/workflows/  automatisation
```
