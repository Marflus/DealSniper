# Contexte pour reprendre le projet (à lire en premier)

Ce fichier résume ce qui n'est ni dans le code ni dans l'historique Git : les préférences de Marius,
les décisions en attente et les limites à respecter. Pour le détail technique : `README.md`, puis
`git log` (chaque commit explique quoi et pourquoi).

## Marius et ses habitudes
- Développeur sous **Windows** ; lance tout par des `.bat` (`start_ui.bat`, `update.bat`, `demo.bat`).
  Projet : `C:\Users\mariu\Documents\Projets\DealSniper`. Interface : http://127.0.0.1:5000
- Écrit en français, souvent vite : répondre en français, simplement, sans jargon.
- Utilise aussi l'interface sur **téléphone** (jeton d'accès : lien affiché au démarrage avec `--host 0.0.0.0`).
- Notifications sur **Telegram** (second message avec le lien complet, pour transférer une annonce).
- Pas de **clé eBay** (inscription développeur refusée).

## Limites à respecter (non négociables)
- **Ne pas aider à contourner les protections anti-robots** : leboncoin (DataDome, Patchright),
  Vinted, Facebook. Les connecteurs `sites/leboncoin.py`, `vinted.py`, `facebook.py` sont ceux de Marius :
  ne pas y ajouter de furtivité, de rotation, de contournement de captcha, etc. Leboncoin le bloque
  régulièrement (« accès refusé, en pause 6 h ») : c'est attendu, la réponse est d'espacer ou de désactiver.
- Ne jamais afficher, copier ou committer de clé (`.env`, `config.yaml` sont ignorés par Git).
- Volume : ne pas augmenter le nombre de pages chargées par site (risque de blocage).

## Fonctionnement à connaître
- Passages : `engine.py` (liste → filtre gratuit → cote → fiche → IA → classement → notifications), un seul à la fois
  (verrou `data/run.lock`, aussi entre programmes).
- IA : notation rapide par lots (Claude Haiku 5.5) ; **analyse approfondie** à la demande (Claude Sonnet 5.5 + recherche
  web + photo) ; **onglet Analyse** pour un lien collé (Claude Opus 5.5, `link_reader.py` puis `deep.analyze_link`,
  historique dans `data/link_analyses.json`).
- **Photo avant l'alerte** (`photos.py`, `analyzer.look_at_photos`, réglage `analyzer.max_photos`) : Haiku regarde la photo
  des mieux classées, une image chacune, aucune page de plus chez le site. Un doute net (autre objet, très abîmé sans que
  le texte le dise) plafonne la note à 6 et donne « à vérifier » ; il ne change **jamais** le prix estimé, car un reflet
  pris pour une fissure ferait disparaître une bonne affaire. Jamais essayé avec de vraies photos : à surveiller.
- **Argent** : une seule règle, dans `costs.py`, utilisée partout. Coût réel = prix + port + frais du site ; marge visée
  30 % de la revente, au moins 10 € (choix de Marius) ; achat max = revente − 10 % − pièce − marge visée. Coût / achat
  max ≤ 1 : acheter ; ≤ 1,25 : négocier ; au-delà : passer. Ne jamais recalculer ces seuils ailleurs.
- **Classement** : `ranking.py` donne l'indice sur 100, le verdict, les raisons et les phrases affichées (`headline`,
  `advice`). Carte, fiche, tri rapide, onglet Analyse, CSV, ordre des notifications : tout vient de là. L'interface
  n'invente pas de verdict. L'indice suit le bénéfice **espéré** (`prospect.py`) : estimation ramenée vers le prix demandé
  quand sa source est fragile, réparation qui peut rater, prix trop beau, contrefaçon, trajet. Essayé sur des marchés
  simulés : trier par bénéfice **affiché** met en tête les valeurs surestimées. L'achat max et le bénéfice affichés ne
  changent pas (`costs.py`). Goûts : `tastes.py`, 8 points au plus, relatifs à la part d'annonces gardées d'habitude.
- **Valeur d'un objet** : `catalog.py` reconnaît le modèle, `market.py` calcule la cote (avec le prix max des recherches :
  une médiane collée au plafond est « tronquée » et n'écarte rien). Moins de 20 annonces : cote complétée par le repère.
  Modèle inconnu : comparaison à son genre, sinon aux annonces semblables de la même recherche (clé commençant par `~`),
  qui guide l'IA sans jamais écarter. `reference.py` : repères par modèle du catalogue, relevés fin décembre 2026 ;
  `analyzer.reference_prices` de `config.yaml` passe avant, et les annonces déjà notées suivent les repères actuels à
  l'affichage (`analyzer.revalue`). L'IA ne décide seule que sans cote ni repère.
- **Genres** (`kinds.py`) : une télé, un écran, un PC de jeu, un portable ou un mini PC courant vaut le prix de ses
  caractéristiques (`tv 55 4k`, `pc portable rtx 3060`). Prix relevés le 1er janvier 2027, à revoir de temps en temps ; les
  annonces vues les remplacent peu à peu (`market._kind_quote`), ramenées au même âge (télé) ou à la même configuration
  (PC). Panne d'une télé : la dalle vaut la télé ; du son sans image, c'est le plus souvent le rétroéclairage
  (`parts.stated_fault`). Essais : `tests/titres/genres.txt`.
- **Reconnaître le modèle** : tout titre et tout mot tapé passe par `utils/text.tidy` (accents, casse, fautes de frappe de
  `utils/spelling.py`). Titre vague (« PC portable Lenovo ») : `described.model_of` lit la description, où seul un nom
  **présenté comme l'objet vendu** compte ; un titre précis a toujours raison. Une clé plus précise se complète **à la
  fin** (`same_model` compare les débuts). Essais : `tests/titres/modeles.txt` et `descriptions.txt`.
- **Configuration et pièces** (`parts.py`) : mémoire et SSD ont triplé en 2026, d'où des prix relevés, à revoir de temps en
  temps. Ils ajustent la valeur, bornent le coût de réparation donné par l'IA et chiffrent ce qui se récupère si la
  réparation rate. Panne ou pièce manquante écrite dans l'annonce : reconnue sans IA (`stated_fault`).
- **Ce que rapporte chaque recherche** : `engine._note_searches` écrit dans chaque annonce la recherche qui l'a trouvée
  (`Ad.query`, avec l'état pour eBay) ; `/api/searches/results` compte celles « à acheter » ou « à négocier ». Un nouveau
  connecteur doit rendre ses annonces dans l'ordre de ses recherches et appeler `self.report` après chacune.
- **Jeux, pièces, accessoires seuls** (`utils/products.py`, réglage `filters.drop_accessories`) : écartés sans IA, sauf si
  une recherche les vise ou si leur prix est celui de l'appareil. Titres d'essai dans `tests/titres/`.
- **Contrôle de l'IA par le texte** (`market.stated_flaw`, `filters.catch_in_text`) : « HS », « sans SSD », « code
  oublié », « échange contre » dans une annonce que l'IA dit saine la font passer « à vérifier ». Tournures dans
  `tests/test_reading.py`.
- Règles changées : augmenter `filters.RULES_VERSION` (les écartées sont réexaminées une fois) et `market.INDEX_VERSION`
  (les prix vus sont réindexés une fois).
- **Annonces écartées** : réexaminées gratuitement si les critères changent (`filters.criteria_id`), si le prix baisse ou
  si le titre change ; les annonces notées ne sont jamais repayées.
- **Liste** : `Database.search` lit les 2 000 annonces notées les plus récentes et, plus loin dans la période, toutes
  celles qui valent le coup (`WORTH_SEEING`) ; le nombre laissé de côté est affiché.
- **Interface** : `app.js` (filtres et tris dans le navigateur, sur les données de `/api/ads`), `triage.js` (tri rapide),
  `style.css`. Marques en base : `favorite`, `hidden`, `reviewed` (déjà triée, remise à zéro si le prix baisse).
  Après une mise à jour, un bandeau demande de relancer `start_ui.bat` tant que l'ancien serveur tourne.
- **Téléphone** (http sur le Wi-Fi) : ni presse-papiers moderne, ni connexion sûre. Copie et messages doivent marcher
  fiche ouverte (`copyText`, `toast`) ; une analyse coupée est redemandée avec le même numéro (`paidApi`, `web/once.py`)
  et n'est donc payée qu'une fois ; une coupure ne vide pas la liste.
- **Planificateur** (dans l'interface, `loop_tick` de `web/app.py`, coupé en démo) : recherches enregistrées en boucle
  (`saved_searches` : `loop`, `every`, 30 min au moins ; horaires dans `data/saved_loops.json`) et passage automatique
  (`schedule.every_minutes`, 60 min au moins, « jamais » par défaut). Une chose à la fois, la plus en retard d'abord.
- **PC de Marius (Windows)** : `awake.py` empêche la veille tant que quelque chose est prévu (`schedule.keep_awake`, jamais
  sur batterie) ; `startup.py` relance l'interface à l'ouverture de session (option coupée par défaut : un fichier dans le
  dossier « Démarrage », pas de clé dans `config.yaml`). Les deux sont essayés pour de vrai par le Windows de GitHub.
- **Entretien** toutes les 5 minutes (`engine.housekeeping`, commun à l'interface et à `watch`) : messages en attente
  (`outbox`, 24 h), rappels de fin d'enchère, sauvegarde du jour (`backup.py`, `data/backups`).
- **Site qui ne donne rien** : `sites/base.py` s'arrête après quelques pages refusées ou muettes, garde ce qui a été lu,
  explique (`SiteProblem`) et photographie la page (`data/diagnostics`, lien « Voir la page reçue »). C'est du diagnostic :
  rien qui insiste ou contourne.
- **Serveur (Docker)** : l'interface seule (`compose.yaml`), pas `watch` qui bloquerait ses recherches. Tout est dans
  `/data` (`DEALSNIPER_DATA_DIR`, `DEALSNIPER_CONFIG`, `DEALSNIPER_ENV`). Un site avec `headless: false` y est ignoré, avec
  l'explication : leboncoin et Facebook restent sur le PC.
- Mode démo (`demo.bat`) : fausses données, aucun appel extérieur (passage, IA, notifications refusés).
- Tests : `python -m pytest -q` ; dans un vrai navigateur : `test_ui_smoke.py` et `test_site_problems.py` (sautés sans
  Playwright sur un PC, jamais sur GitHub). `conftest.py` coupe Internet et n'utilise jamais le vrai `.env`. GitHub vérifie
  chaque envoi sur `main` sous Windows et Linux, `start_ui.bat` et l'image Docker compris (`tests.yml`).

## Goûts de Marius pour l'interface
- « Plus épurée » ; pas de pictogrammes dans la barre de tri (« Enlève les logo ») ; « Réparabilité » plutôt que « facile ».
- Telegram court ; second message avec le lien complet, pour transférer une annonce.
- Il cherche surtout de l'**électronique** (pas la mode ni les chaussures).

## Décisions prises
- Volume : exploiter en entier les pages déjà chargées (Vinted 96 par page), sans en charger de plus.
- Vinted : le texte du vendeur n'est lu que pour les 15 mieux notées par passage, puis elles sont renotées.
- leboncoin : 1 page par recherche, passages espacés (1 h à 1 h 30), arrêt au premier blocage, pause de 6 h.
  Descriptions non lues (`fetch_details: false`) ; Marius verra plus tard.
- Frais : Vinted 5 % + 0,70 € (vérifié) et ≈ 5 € de port (estimé) ; leboncoin livré 5 % + 0,70 € (**non confirmé par
  une source officielle**). Réglables dans `fees`.

## Limites connues
- Distance : jamais utilisée pour écarter une annonce sans ville connue.
- La note rapide n'a souvent que le titre : une annonce sans cote ni repère reste « estimée par l'IA seule » (écrit sur la
  carte). L'analyse approfondie tranche.
- Les vrais sites et les vrais appels à Claude ne sont pas testables depuis la session cloud (réseau limité, pas de clé) :
  la session locale, sur le PC de Marius, peut le faire avec ses données.
