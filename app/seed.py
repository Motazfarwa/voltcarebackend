"""Populate the database with the catalog, products, guides and the admin user.

Run:  python -m app.seed          (safe to run several times)
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.config import get_settings
from app.database import Base, SessionLocal, engine
from app.models import Brand, FaultCode, Guide, Product, Symptom, User, VehicleModel
from app.security import hash_password
from app.utils import slugify

settings = get_settings()

# brand -> [(name, powertrain, body, year_start, year_end, kWh, voltage, chemistry)]
VEHICLES: dict[str, list[tuple]] = {
    "Toyota": [
        ("Prius II", "HEV", "Berline", 2003, 2009, 1.3, 202, "NiMH"),
        ("Prius III", "HEV", "Berline", 2009, 2015, 1.3, 202, "NiMH"),
        ("Prius IV", "HEV", "Berline", 2016, 2022, 0.75, 207, "Li-ion"),
        ("Auris Hybride", "HEV", "Compacte", 2010, 2018, 1.3, 202, "NiMH"),
        ("Yaris Hybride III", "HEV", "Citadine", 2012, 2020, 0.9, 144, "NiMH"),
        ("Yaris Hybride IV", "HEV", "Citadine", 2020, None, 0.76, 178, "Li-ion"),
        ("Corolla Hybride", "HEV", "Compacte", 2019, None, 1.4, 216, "NiMH"),
        ("C-HR Hybride", "HEV", "SUV", 2016, 2023, 1.3, 202, "NiMH"),
        ("RAV4 Hybride", "HEV", "SUV", 2019, None, 1.6, 245, "NiMH"),
    ],
    "Lexus": [
        ("CT 200h", "HEV", "Compacte", 2011, 2022, 1.3, 202, "NiMH"),
        ("NX 300h", "HEV", "SUV", 2014, 2021, 1.6, 245, "NiMH"),
        ("RX 450h", "HEV", "SUV", 2009, 2022, 1.9, 288, "NiMH"),
    ],
    "Honda": [
        ("Insight", "HEV", "Berline", 2009, 2014, 0.58, 101, "NiMH"),
        ("Jazz Hybrid", "HEV", "Citadine", 2020, None, 0.9, 173, "Li-ion"),
        ("CR-V Hybrid", "HEV", "SUV", 2018, None, 1.0, 259, "Li-ion"),
    ],
    "Renault": [
        ("Zoe", "EV", "Citadine", 2013, 2024, 52, 400, "Li-ion"),
        ("Clio E-Tech", "HEV", "Citadine", 2020, None, 1.2, 230, "Li-ion"),
        ("Captur E-Tech Plug-in", "PHEV", "SUV", 2020, None, 9.8, 400, "Li-ion"),
        ("Mégane E-Tech Electric", "EV", "Compacte", 2022, None, 60, 400, "Li-ion"),
    ],
    "Peugeot": [
        ("e-208", "EV", "Citadine", 2019, None, 50, 400, "Li-ion"),
        ("3008 Hybrid4", "PHEV", "SUV", 2019, None, 13.2, 300, "Li-ion"),
        ("508 Hybrid", "PHEV", "Berline", 2019, None, 11.8, 300, "Li-ion"),
    ],
    "Citroën": [
        ("ë-C4", "EV", "Compacte", 2020, None, 50, 400, "Li-ion"),
        ("C5 Aircross Hybrid", "PHEV", "SUV", 2020, None, 13.2, 300, "Li-ion"),
    ],
    "Hyundai": [
        ("Ioniq Hybrid", "HEV", "Compacte", 2016, 2022, 1.56, 240, "Li-ion polymère"),
        ("Kona Electric", "EV", "SUV", 2018, None, 64, 356, "Li-ion"),
        ("Tucson Hybrid", "HEV", "SUV", 2020, None, 1.49, 270, "Li-ion polymère"),
    ],
    "Kia": [
        ("Niro Hybrid", "HEV", "SUV", 2016, None, 1.56, 240, "Li-ion polymère"),
        ("e-Niro", "EV", "SUV", 2018, None, 64, 356, "Li-ion"),
        ("Sportage HEV", "HEV", "SUV", 2021, None, 1.49, 270, "Li-ion polymère"),
    ],
    "MG": [
        ("ZS EV", "EV", "SUV", 2019, None, 51, 400, "LFP"),
        ("MG4 Electric", "EV", "Compacte", 2022, None, 64, 400, "Li-ion NMC"),
        ("EHS", "PHEV", "SUV", 2021, None, 16.6, 350, "Li-ion"),
        ("Cyberster", "EV", "Cabriolet", 2023, None, 77, 400, "Li-ion NMC"),
    ],
    "Tesla": [
        ("Model S", "EV", "Berline", 2012, None, 85, 400, "Li-ion NCA"),
        ("Model 3", "EV", "Berline", 2017, None, 60, 350, "LFP / NCA"),
        ("Model Y", "EV", "SUV", 2020, None, 75, 350, "Li-ion"),
    ],
    "Volkswagen": [
        ("e-Golf", "EV", "Compacte", 2014, 2020, 35.8, 323, "Li-ion"),
        ("Golf GTE", "PHEV", "Compacte", 2014, None, 13, 350, "Li-ion"),
        ("ID.3", "EV", "Compacte", 2020, None, 58, 400, "Li-ion NMC"),
    ],
    "Nissan": [
        ("Leaf I", "EV", "Compacte", 2011, 2017, 24, 360, "Li-ion"),
        ("Leaf II", "EV", "Compacte", 2018, None, 40, 350, "Li-ion"),
    ],
    "BMW": [
        ("i3", "EV", "Citadine", 2013, 2022, 33, 360, "Li-ion"),
        ("330e", "PHEV", "Berline", 2016, None, 12, 350, "Li-ion"),
    ],
    "Fiat": [("500e", "EV", "Citadine", 2020, None, 42, 400, "Li-ion")],
    "BYD": [("Atto 3", "EV", "SUV", 2022, None, 60.5, 400, "LFP Blade")],
}

SYMPTOMS = [
    ("Voyant « Vérifier le système hybride »", "voyant", 5, "Le voyant triangle rouge ou le message système hybride s'affiche au tableau de bord.", "Arrêtez-vous en sécurité, lisez les codes défaut et faites un diagnostic rapidement."),
    ("Autonomie électrique en forte baisse", "autonomie", 3, "Le véhicule roule beaucoup moins longtemps en mode électrique qu'avant.", "Souvent un déséquilibre des modules : un équilibrage peut suffire."),
    ("Jauge de batterie qui chute brutalement", "autonomie", 4, "Le niveau de charge passe de plein à vide (ou l'inverse) en quelques minutes.", "Signe typique d'un ou plusieurs modules faibles."),
    ("Moteur thermique qui tourne en permanence", "puissance", 3, "Le moteur essence ne s'arrête presque plus, même à l'arrêt.", "La batterie ne retient plus la charge : diagnostic conseillé."),
    ("Perte de puissance à l'accélération", "puissance", 4, "Le véhicule manque de reprise, surtout en côte ou en dépassement.", "Faites contrôler la tension de chaque module."),
    ("Consommation de carburant en hausse", "puissance", 2, "La consommation a augmenté de plus de 15 % sans raison apparente.", "Contrôlez aussi le ventilateur et le filtre de refroidissement batterie."),
    ("Ventilateur de batterie bruyant", "thermique", 2, "Un souffle important sort de la grille près de la banquette arrière.", "Nettoyez la grille et le filtre : une batterie qui chauffe s'use vite."),
    ("Batterie qui chauffe anormalement", "thermique", 4, "Message de température ou odeur de chaud à l'arrière du véhicule.", "Ne forcez pas : la chaleur accélère la dégradation des cellules."),
    ("Recharge lente ou interrompue", "charge", 3, "La recharge (VE / hybride rechargeable) s'arrête ou prend beaucoup plus de temps.", "Testez une autre borne ; si le problème persiste, diagnostic du chargeur embarqué."),
    ("Le véhicule ne démarre pas (READY absent)", "voyant", 5, "Le témoin READY ne s'allume pas, le véhicule refuse de démarrer.", "Vérifiez d'abord la batterie 12 V auxiliaire, cause fréquente et peu coûteuse."),
]

FAULT_CODES = [
    ("P0A80", "Remplacer la batterie hybride", "Le calculateur a détecté un écart de tension trop important entre les blocs de la batterie haute tension.", 5, ["Un ou plusieurs modules affaiblis", "Déséquilibre des cellules", "Corrosion des barres de connexion"], "Diagnostic module par module : réparation (remplacement des modules faibles + équilibrage) ou batterie reconditionnée.", True),
    ("P0A7F", "Détérioration de la batterie hybride", "Capacité de la batterie haute tension inférieure au seuil attendu.", 4, ["Vieillissement des cellules", "Cycles de charge profonds répétés", "Surchauffe"], "Test de capacité et équilibrage ; remplacement des modules si nécessaire.", True),
    ("P3000", "Dysfonctionnement du contrôle de la batterie", "Code générique (Toyota/Lexus) indiquant un défaut du système de gestion de la batterie.", 4, ["Défaut de module", "Problème de capteur", "Calculateur batterie (BMS)"], "Lire les codes associés pour identifier la cause exacte.", True),
    ("P0AFA", "Tension du système batterie hybride basse", "La tension globale de la batterie haute tension est trop basse.", 4, ["Modules déchargés ou défectueux", "Véhicule immobilisé longtemps"], "Recharge contrôlée puis contrôle des modules.", True),
    ("P0A1F", "Module de contrôle de la batterie (BECM)", "Défaut interne ou de communication du calculateur de gestion de la batterie.", 3, ["Calculateur défectueux", "Connecteur oxydé", "Alimentation 12 V faible"], "Contrôler la batterie 12 V et la connectique avant tout remplacement.", True),
    ("P0AA6", "Défaut d'isolement haute tension", "Fuite d'isolement détectée entre le circuit haute tension et la masse du véhicule.", 5, ["Infiltration d'humidité", "Câble HT endommagé", "Compresseur de climatisation électrique"], "Ne pas intervenir soi-même : contrôle d'isolement par un technicien habilité.", False),
    ("P0A9C", "Capteur de température batterie A – plage/performance", "La température mesurée par le capteur est incohérente.", 2, ["Capteur défectueux", "Faisceau endommagé"], "Remplacement du capteur ; vérifier le refroidissement.", True),
    ("P0A82", "Ventilateur de refroidissement batterie – performance", "Le ventilateur ne refroidit pas correctement la batterie.", 3, ["Filtre ou grille obstrués", "Moteur de ventilateur usé"], "Nettoyage du circuit de refroidissement, remplacement du ventilateur si besoin.", True),
    ("P0A94", "Performance du convertisseur DC/DC", "Le convertisseur qui alimente le réseau 12 V depuis la batterie HT ne fonctionne pas correctement.", 4, ["Convertisseur défectueux", "Batterie 12 V en fin de vie"], "Diagnostic du convertisseur et de la batterie 12 V.", False),
    ("P0A0D", "Circuit de verrouillage haute tension (interlock) – haut", "Le circuit de sécurité HT est ouvert (connecteur ou capot de service mal en place).", 4, ["Connecteur de service mal enclenché", "Faisceau interlock coupé"], "Vérifier la prise de service et les connecteurs HT (technicien habilité).", False),
    ("P0B3B", "Capteur de tension bloc A – plage/performance", "Lecture de tension incohérente sur un bloc de cellules.", 3, ["Module faible", "Fil de mesure corrodé"], "Contrôle des tensions bloc par bloc et des fils de mesure.", True),
]

# name, category, price, compare_at, stock, warranty, capacity, voltage, short, compat (model names or "*HEV:Toyota,Lexus")
PRODUCTS = [
    ("Batterie hybride reconditionnée – Prius II / III, Auris, CT 200h", "hv_pack_reconditioned", 1290, 2990, 6, 24, "6,5 Ah", "201,6 V", "28 modules NiMH testés, appariés et équilibrés. Échange standard.", ["Prius II", "Prius III", "Auris Hybride", "CT 200h"]),
    ("Batterie hybride reconditionnée – Yaris Hybride III", "hv_pack_reconditioned", 990, 2490, 4, 24, "6,5 Ah", "144 V", "20 modules NiMH sélectionnés, test de capacité individuel.", ["Yaris Hybride III"]),
    ("Batterie hybride reconditionnée – RAV4 / NX 300h / C-HR", "hv_pack_reconditioned", 1590, 3490, 3, 24, "6,5 Ah", "244,8 V", "Pack NiMH haute capacité, équilibré sur banc.", ["RAV4 Hybride", "NX 300h", "C-HR Hybride"]),
    ("Batterie hybride neuve – Prius IV / Corolla Hybride", "hv_pack_new", 2190, 3290, 2, 36, "3,6 Ah", "207 V", "Pack neuf qualité équivalente origine, garantie 36 mois.", ["Prius IV", "Corolla Hybride"]),
    ("Module NiMH 7,2 V testé – Toyota / Lexus", "hv_module", 49, 89, 120, 12, "6,5 Ah", "7,2 V", "Module unitaire testé en capacité (>90 %). Idéal pour réparation.", ["Prius II", "Prius III", "Auris Hybride", "CT 200h", "Yaris Hybride III", "C-HR Hybride", "RAV4 Hybride", "NX 300h"]),
    ("Module Li-ion reconditionné – Renault Zoe", "hv_module", 690, 1190, 5, 12, "65 Ah", "15 V", "Module 41/52 kWh testé et équilibré ; montage en atelier uniquement.", ["Zoe"]),
    ("Module Li-ion reconditionné – Nissan Leaf", "hv_module", 450, 850, 8, 12, "33 Ah", "7,6 V", "Module Leaf 24/30 kWh, capacité contrôlée >85 %.", ["Leaf I", "Leaf II"]),
    ("Batterie hybride reconditionnée – Honda Insight", "hv_pack_reconditioned", 1090, 2190, 2, 24, "5,75 Ah", "100,8 V", "Pack NiMH reconditionné, sticks testés individuellement.", ["Insight"]),
    ("Batterie 12 V AGM 45 Ah – auxiliaire hybride", "battery_12v", 189, 249, 25, 24, "45 Ah", "12 V", "Batterie auxiliaire AGM pour Toyota/Lexus hybrides (évent intégré).", ["Prius II", "Prius III", "Prius IV", "Auris Hybride", "Yaris Hybride III", "Yaris Hybride IV", "Corolla Hybride", "C-HR Hybride", "CT 200h"]),
    ("Batterie 12 V AGM 70 Ah Start & Stop", "battery_12v", 219, 279, 30, 36, "70 Ah – 760 A", "12 V", "AGM haute performance pour véhicules hybrides et thermiques Start & Stop.", ["RAV4 Hybride", "NX 300h", "RX 450h", "3008 Hybrid4", "508 Hybrid", "C5 Aircross Hybrid", "330e", "Golf GTE", "EHS", "Tucson Hybrid", "Sportage HEV"]),
    ("Batterie 12 V lithium LiFePO4 – véhicule électrique", "battery_12v", 349, 449, 12, 48, "20 Ah", "12,8 V", "Batterie de servitude ultra légère pour VE, durée de vie 4x supérieure.", ["Model 3", "Model Y", "Model S", "Zoe", "e-208", "ë-C4", "ID.3", "MG4 Electric", "ZS EV", "Kona Electric", "e-Niro", "i3"]),
    ("Chargeur mainteneur intelligent 12 V", "charger", 79, 109, 40, 24, "5 A", "12 V", "Maintient la batterie 12 V en charge lors d'immobilisations prolongées.", []),
    ("Wallbox 7,4 kW avec installation", "charger", 1190, 1490, 10, 36, "32 A", "230 V", "Borne de recharge domestique, installation par électricien IRVE incluse.", []),
    ("Câble de recharge Type 2 – 7 m", "accessory", 169, 219, 30, 24, "32 A", "230/400 V", "Câble mode 3 compatible toutes bornes publiques.", []),
]

GUIDES = [
    ("Comment savoir si ma batterie hybride est fatiguée ?", "diagnostic", 5,
     "Les 6 signes qui ne trompent pas, et ce qu'il faut faire avant que la panne n'arrive.",
     """## Les signes d'alerte

1. **Le moteur thermique tourne plus souvent** qu'avant, même en ville.
2. **La jauge de charge saute** brusquement de plein à vide.
3. **La consommation augmente** de plus de 15 %.
4. **Le ventilateur de batterie** souffle fort et souvent.
5. **Perte de puissance** dans les côtes.
6. **Voyant « Vérifier le système hybride »** au tableau de bord.

## Que faire ?

Faites un **diagnostic gratuit** : nous mesurons chaque module pour savoir si une réparation suffit.
Dans 70 % des cas, remplacer quelques modules et équilibrer la batterie coûte **3 à 5 fois moins cher** qu'une batterie neuve constructeur."""),
    ("Réparer ou remplacer sa batterie hybride : le vrai comparatif", "conseils", 6,
     "Réparation, reconditionné ou neuf : coûts, durée de vie et garanties comparés.",
     """## Trois options

| Option | Prix indicatif | Garantie |
|---|---|---|
| Réparation (modules + équilibrage) | 400 – 1 200 € | 12 à 24 mois |
| Batterie reconditionnée | 1 000 – 2 500 € | 24 mois |
| Batterie neuve constructeur | 3 000 – 6 000 € | 36 mois et + |

## Notre conseil

Si moins de 20 % des modules sont faibles, **la réparation est la plus rentable**.
Au-delà, une batterie **reconditionnée** offre le meilleur rapport prix / durée de vie."""),
    ("Batterie 12 V d'une hybride : la panne n°1 souvent oubliée", "entretien", 4,
     "Votre hybride ne démarre plus ? Avant d'accuser la batterie haute tension, vérifiez la 12 V.",
     """La batterie **12 V auxiliaire** alimente les calculateurs. Si elle est faible, le témoin **READY** ne s'allume pas.

- Durée de vie moyenne : **4 à 6 ans**
- Tension au repos normale : **12,4 à 12,8 V**
- En dessous de **12,2 V** : à recharger ou remplacer

Pensez au **chargeur mainteneur** si le véhicule reste immobilisé plus de 2 semaines."""),
    ("Prolonger la vie de la batterie de sa voiture électrique", "entretien", 5,
     "Les bonnes habitudes de charge pour garder un maximum d'autonomie année après année.",
     """## Les 5 règles d'or

1. Restez entre **20 % et 80 %** au quotidien.
2. Limitez la **recharge rapide** aux longs trajets.
3. Évitez de laisser la voiture **à 100 % en plein soleil**.
4. Préconditionnez la batterie l'hiver avant de rouler.
5. Faites un **contrôle de l'état de santé (SoH)** tous les 2 ans."""),
    ("Codes défaut P0A80 et P0A7F : que signifient-ils ?", "codes", 4,
     "Les deux codes les plus fréquents sur Toyota et Lexus hybrides expliqués simplement.",
     """**P0A80** : écart de tension entre blocs → un ou plusieurs modules sont faibles.

**P0A7F** : la capacité globale a baissé → la batterie vieillit.

Ces codes **ne signifient pas forcément** qu'il faut une batterie neuve : une réparation ciblée suffit souvent."""),
    ("Acheter une hybride d'occasion : contrôler la batterie", "conseils", 5,
     "Ce qu'il faut vérifier sur la batterie avant de signer.",
     """- Demandez un **rapport de diagnostic batterie** récent.
- Vérifiez l'historique d'entretien du **ventilateur** de batterie.
- Faites un essai routier avec la **climatisation** allumée.
- Négociez le prix si l'état de santé est inférieur à **80 %**."""),
]


def seed() -> None:
    Base.metadata.create_all(bind=engine)
    from app import migrations
    migrations.upgrade(engine)
    db = SessionLocal()
    try:
        # admin
        if not db.scalar(select(User).where(User.email == settings.ADMIN_EMAIL.lower())):
            db.add(User(email=settings.ADMIN_EMAIL.lower(), full_name="Manager", is_admin=True,
                        hashed_password=hash_password(settings.ADMIN_PASSWORD)))
            print(f"✔ admin user {settings.ADMIN_EMAIL}")

        if not db.scalar(select(Brand.id).limit(1)):
            models_by_name: dict[str, VehicleModel] = {}
            for brand_name, models in VEHICLES.items():
                brand = Brand(name=brand_name, slug=slugify(brand_name))
                db.add(brand)
                for (name, pt, body, y0, y1, kwh, volt, chem) in models:
                    vm = VehicleModel(name=name, slug=slugify(f"{brand_name}-{name}"), powertrain=pt, body_type=body,
                                      year_start=y0, year_end=y1, battery_kwh=kwh, battery_voltage=volt,
                                      battery_chemistry=chem)
                    brand.models.append(vm)
                    models_by_name[name] = vm
            for (title, cat, sev, desc, advice) in SYMPTOMS:
                db.add(Symptom(slug=slugify(title), title=title, category=cat, severity=sev, description=desc, advice=advice))
            for (code, title, desc, sev, causes, action, can_drive) in FAULT_CODES:
                db.add(FaultCode(code=code, title=title, description=desc, severity=sev, possible_causes=causes,
                                 recommended_action=action, can_drive=can_drive))
            for i, (name, cat, price, cmp, stock, warr, cap, volt, short, compat) in enumerate(PRODUCTS, start=1):
                p = Product(sku=f"VC-{i:04d}", name=name, slug=slugify(name), category=cat, price=price,
                            compare_at_price=cmp, stock=stock, warranty_months=warr, capacity=cap, voltage=volt,
                            short_description=short,
                            description=short + "\n\nInstallation possible en atelier ou à domicile. Reprise de l'ancienne batterie incluse.")
                p.compatible_models = [models_by_name[n] for n in compat if n in models_by_name]
                db.add(p)
            now = datetime.now(timezone.utc)
            for i, (title, cat, minutes, excerpt, content) in enumerate(GUIDES):
                db.add(Guide(slug=slugify(title), title=title, category=cat, read_minutes=minutes, excerpt=excerpt,
                             content=content, published_at=now - timedelta(days=i * 9)))
            print("✔ catalog, products, symptoms, fault codes and guides")
        db.commit()
    finally:
        db.close()


if __name__ == "__main__":
    seed()
