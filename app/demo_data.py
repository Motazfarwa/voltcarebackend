"""Fill the database with ~6 months of realistic sample activity for demos.

    python -m app.demo_data                    on an empty CRM: activity spread over all websites
    python -m app.demo_data --site ampere      add activity for ONE website (keeps existing data)
    python -m app.demo_data --site cellia --leads 80

The website slugs are the ones in SITES (backend/.env).

All people, emails and phone numbers are fictional (exemple.fr domain, 06 00 … numbers).
"""
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.database import SessionLocal
from app.models import (
    Appointment, CallMessage, CallReport, CallSession, Document, Expense, Lead, MailMessage,
)
from app.services import crm

UTC = timezone.utc
R = random.Random(42)
SITES_W = ["voltcare", "ampere", "cellia"]

FIRST = ["Carole", "Thomas", "Sophie", "Karim", "Julie", "Nicolas", "Amandine", "Yanis", "Claire", "Mehdi", "Laura", "Hugo",
         "Inès", "Julien", "Camille", "Rachid", "Élodie", "Antoine", "Sarah", "Maxime", "Nadia", "Paul", "Léa", "Samir",
         "Manon", "Florian", "Chloé", "Bastien", "Lina", "Olivier", "Emma", "Romain", "Aurélie", "Kévin", "Marine", "Hamza"]
LAST = ["Burnet", "Martin", "Bernard", "Haddad", "Moreau", "Lefèvre", "Garnier", "Benali", "Roux", "Fontaine", "Girard",
        "Chevalier", "Mercier", "Lambert", "Bonnet", "Dupuis", "Faure", "Rousseau", "Blanc", "Guerin", "Muller", "Henry",
        "Perrin", "Morel", "Fournier", "Masson", "Marchand", "Duval", "Denis", "Lemoine", "Brunet", "Gauthier"]
CITIES = ["Lyon", "Villeurbanne", "Vénissieux", "Bron", "Caluire-et-Cuire", "Écully", "Saint-Priest", "Vaulx-en-Velin",
          "Oullins", "Tassin-la-Demi-Lune", "Meyzieu", "Rillieux-la-Pape"]
VEHICLES = [("Toyota Prius III", 2011), ("Toyota Prius II", 2008), ("Toyota Auris Hybride", 2014), ("Toyota Yaris Hybride", 2015),
            ("Toyota C-HR Hybride", 2018), ("Toyota RAV4 Hybride", 2020), ("Lexus CT 200h", 2013), ("Lexus NX 300h", 2016),
            ("Renault Zoe", 2016), ("Nissan Leaf", 2014), ("Peugeot e-208", 2021), ("Hyundai Ioniq Hybrid", 2017),
            ("Kia Niro Hybrid", 2018), ("Honda Insight", 2011), ("Tesla Model 3", 2019), ("MG ZS EV", 2021)]
SOURCES = ["google_ads"] * 6 + ["site_diagnostic"] * 5 + ["appel"] * 5 + ["contact"] * 3 + ["recommandation"] * 2 + ["boutique"]

QUOTES = [
    [("Diagnostic complet de la batterie haute tension", 1, 0), ("Remplacement de 3 modules NiMH 7,2 V testés et appariés", 3, 49),
     ("Main d'œuvre : dépose, réparation et repose du pack", 1, 290), ("Équilibrage complet du pack (charge / décharge)", 1, 149)],
    [("Diagnostic complet de la batterie haute tension", 1, 0), ("Batterie hybride reconditionnée – 28 modules, garantie 24 mois", 1, 1290),
     ("Main d'œuvre : dépose et pose", 1, 180), ("Reprise et recyclage de l'ancienne batterie", 1, 0)],
    [("Remplacement de 2 modules NiMH 7,2 V testés", 2, 49), ("Main d'œuvre réparation", 1, 240), ("Nettoyage du circuit de refroidissement batterie", 1, 79)],
    [("Équilibrage complet du pack", 1, 149), ("Contrôle de l'état de santé (SoH) avec rapport", 1, 59)],
    [("Batterie 12 V AGM 45 Ah – auxiliaire hybride", 1, 189), ("Pose à domicile", 1, 89)],
    [("Module Li-ion reconditionné – Renault Zoe", 2, 690), ("Main d'œuvre véhicule électrique (habilitation HT)", 1, 420),
     ("Contrôle d'isolement haute tension", 1, 90)],
    [("Batterie hybride reconditionnée – RAV4 / NX 300h", 1, 1590), ("Main d'œuvre : dépose et pose", 1, 220)],
    [("Remplacement du ventilateur de refroidissement batterie", 1, 165), ("Main d'œuvre", 1, 95)],
]

INBOX = [
    ("Question sur le devis", "Bonjour, est-ce que la garantie de 24 mois couvre aussi les modules qui n'ont pas été remplacés ? Merci."),
    ("Disponibilités pour le rendez-vous", "Bonjour, je peux passer jeudi matin ou vendredi après-midi. Qu'est-ce qui vous arrange ?"),
    ("Devis accepté", "Bonjour, c'est d'accord pour le devis. Quand pouvez-vous intervenir ?"),
    ("Voyant hybride allumé", "Bonjour, le voyant « vérifier le système hybride » s'est allumé ce matin sur ma Prius. Est-ce que je peux encore rouler ?"),
    ("Facture pour mon assurance", "Bonjour, pourriez-vous m'envoyer la facture au format PDF pour mon assurance ? Merci beaucoup."),
    ("Merci !", "Bonjour, la voiture roule parfaitement depuis la réparation, plus aucun voyant. Merci à toute l'équipe."),
    ("Batterie 12 V", "Bonjour, avez-vous en stock la batterie 12 V pour une Yaris hybride de 2015 ? Avec la pose à domicile ?"),
    ("Autonomie de ma Zoe", "Bonjour, ma Zoe ne fait plus que 140 km. Un équilibrage peut-il suffire ?"),
]

CALL_SUMMARIES = [
    ("devis", "rdv_pris", "Le client signale un voyant hybride allumé et demande un prix. Le conseiller explique la réparation par module et fixe un diagnostic gratuit.", 82, 86),
    ("diagnostic", "rdv_pris", "Baisse d'autonomie constatée. Diagnostic gratuit planifié en atelier.", 74, 80),
    ("information", "information_donnee", "Questions sur la garantie et les délais. Informations données, pas de rendez-vous.", 38, 70),
    ("suivi_commande", "a_rappeler", "Le client demande la date de pose de sa batterie. Rappel promis dans la journée.", 55, 58),
    ("devis", "devis_a_envoyer", "Demande de devis pour une batterie reconditionnée. Devis à envoyer par email.", 68, 77),
    ("achat_batterie", "vente", "Achat d'une batterie 12 V avec pose à domicile, rendez-vous confirmé.", 90, 91),
    ("reclamation", "a_rappeler", "Client mécontent du délai. Le conseiller s'excuse et promet un rappel avec une date ferme.", 45, 62),
]


def rnd_phone():
    return f"06 {R.randint(10, 99)} {R.randint(10, 99)} {R.randint(10, 99)} {R.randint(10, 99)}"


def email_of(first, last):
    norm = lambda s: s.lower().replace("é", "e").replace("è", "e").replace("ë", "e").replace("ï", "i").replace(" ", "")
    return f"{norm(first)}.{norm(last)}@exemple.fr"


def run(only_site: str | None = None, n_leads: int | None = None):
    global R
    from app.config import get_settings

    sites = list(get_settings().sites)
    db = SessionLocal()
    try:
        if only_site:
            if only_site not in sites:
                print(f"Unknown website '{only_site}'. Websites in SITES: {', '.join(sites)}")
                return
            if db.scalar(select(func.count(Document.id)).where(Document.site == only_site)):
                print(f"Website '{only_site}' already has quotes/invoices – nothing done (delete them first to start again).")
                return
            R = random.Random(f"demo-{only_site}")
        elif db.scalar(select(func.count(Document.id))):
            print("CRM already contains data – nothing done. To add data for one website: python -m app.demo_data --site <slug>")
            return
        now = datetime.now(UTC)
        if not only_site:
            crm.set_company(db, {"manager_name": "Mehdi"})
        company = crm.get_company(db, only_site)
        weights = [55, 25, 20] + [10] * max(0, len(sites) - 3)
        pick_site = (lambda: only_site) if only_site else (lambda: R.choices(sites, weights=weights[:len(sites)])[0])
        leads = []
        new_docs = []
        # ---------------------------------------------------------- leads + documents
        for i in range(n_leads or (70 if only_site else 190)):
            first, last = R.choice(FIRST), R.choice(LAST)
            veh, year = R.choice(VEHICLES)
            created = now - timedelta(days=175 * (R.random() ** 1.5), hours=R.randint(0, 10))
            created = min(created, now - timedelta(hours=2))
            lead = Lead(site=pick_site(), name=f"{first} {last}", email=email_of(first, last), phone=rnd_phone(), city=R.choice(CITIES),
                        vehicle=f"{veh} · {year}", source=R.choice(SOURCES), created_at=created, updated_at=created)
            db.add(lead)
            db.flush()
            crm.add_event(db, lead, "created", f"Lead créé ({crm.SOURCE_LABELS[lead.source]})", "", at=created)
            if lead.source == "google_ads":
                crm.add_event(db, lead, "visit", "Visite : page « Réparation batterie hybride »", "Campagne Google Ads « batterie prius »", at=created - timedelta(minutes=4))
            leads.append(lead)
            fate = R.random()
            t = created + timedelta(hours=R.randint(1, 30))
            if fate < 0.12 and (now - created).days < 3:
                continue  # brand new, untouched
            crm.add_event(db, lead, "call", "Appel avec un conseiller", R.choice(CALL_SUMMARIES)[2], at=t)
            lead.status = "contacte"
            if fate < 0.22:
                if (now - created).days > 20 and R.random() < .5:
                    lead.status = "perdu"
                    crm.add_event(db, lead, "status", "Statut : Perdu", "A choisi une batterie neuve chez le concessionnaire", at=t + timedelta(days=5))
                continue
            # quote
            tpl = R.choice(QUOTES + [QUOTES[0], QUOTES[1], QUOTES[5], QUOTES[6], QUOTES[0]])
            lines, sub, vat, total = crm.compute_totals([{"label": l, "qty": q, "unit_price": p, "vat": 20} for l, q, p in tpl])
            qt = t + timedelta(hours=R.randint(2, 48))
            if qt > now:
                qt = now - timedelta(hours=1)
            quote = Document(kind="devis", site=lead.site, number=f"TMP-Q{lead.id}", lead_id=lead.id, client_name=lead.name, client_email=lead.email,
                             client_phone=lead.phone, client_address=lead.city, vehicle=lead.vehicle, lines=lines, subtotal=sub,
                             vat_total=vat, total=total, status="envoye", issued_at=qt, sent_at=qt, valid_until=qt + timedelta(days=30))
            db.add(quote)
            db.flush()
            new_docs.append(quote)
            lead.value_estimate = total
            lead.status = "devis_envoye"
            crm.add_event(db, lead, "quote_sent", f"Devis envoyé", crm.fmt_eur(total), "document", quote.id, at=qt)
            crm.log_mail(db, direction="out", to=lead.email, subject=f"Votre devis – {crm.fmt_eur(total)}",
                         body_html=crm.render_document_html(quote, crm.get_company(db, lead.site), for_email=True), lead=lead, at=qt)
            if fate < 0.40 or (now - qt).days < 2:
                continue
            if fate < 0.48:
                quote.status = "refuse"
                lead.status = "perdu"
                crm.add_event(db, lead, "status", "Devis refusé", "Trouvé moins cher ailleurs", at=qt + timedelta(days=3))
                continue
            at = qt + timedelta(days=R.randint(1, 4), hours=R.randint(0, 6))
            if at > now:
                continue
            quote.status, quote.accepted_at = "accepte", at
            lead.status = "gagne"
            crm.add_event(db, lead, "quote_accepted", "Devis accepté", crm.fmt_eur(total), "document", quote.id, at=at)
            inv = Document(kind="facture", site=lead.site, number=f"TMP-F{lead.id}", lead_id=lead.id, quote_id=quote.id, client_name=lead.name,
                           client_email=lead.email, client_phone=lead.phone, client_address=lead.city, vehicle=lead.vehicle,
                           lines=lines, subtotal=sub, vat_total=vat, total=total, status="envoye",
                           issued_at=at + timedelta(days=R.randint(1, 6)), notes="Suite à votre devis.")
            if inv.issued_at > now:
                inv.issued_at = now - timedelta(hours=3)
            db.add(inv)
            db.flush()
            new_docs.append(inv)
            crm.add_event(db, lead, "invoice", "Facture émise", crm.fmt_eur(total), "document", inv.id, at=inv.issued_at)
            if (now - inv.issued_at).days >= 2 and ((now - inv.issued_at).days > 40 or R.random() < .8):
                inv.status, inv.paid_at = "payee", inv.issued_at + timedelta(days=R.randint(0, 8))
                if inv.paid_at > now:
                    inv.paid_at = now - timedelta(hours=1)
                crm.add_event(db, lead, "payment", "Paiement reçu", crm.fmt_eur(total), "document", inv.id, at=inv.paid_at)
        db.flush()
        # numbering in chronological order
        prefix = only_site[:3].upper() if only_site else "VC"
        for kind in ("devis", "facture"):
            docs = sorted((d for d in new_docs if d.kind == kind), key=lambda d: d.issued_at)
            for n, d in enumerate(docs, 1):
                d.number = f"{prefix}-{'DEV' if kind == 'devis' else 'FAC'}-{d.issued_at.year}-{n:04d}"
        # ---------------------------------------------------------- historic phone calls (for analytics)
        for k in range(18 if only_site else 46):
            lead = R.choice(leads)
            started = now - timedelta(days=R.randint(1, 60), hours=R.randint(0, 9), minutes=R.randint(0, 59))
            started = started.replace(hour=R.randint(8, 18))
            missed = R.random() < .12
            c = CallSession(site=lead.site, call_sid=f"CA_hist_{only_site or 'all'}_{k}", channel="phone", from_number=lead.phone.replace(" ", ""), to_number="+33123456789",
                            status="missed" if missed else "completed", answered=not missed, employee_number="+33612000001",
                            transcript_status="done" if not missed else "none", started_at=started,
                            ended_at=started + timedelta(minutes=2), duration_seconds=R.randint(20, 40) if missed else R.randint(70, 420))
            db.add(c)
            db.flush()
            intent, outcome, summary, ls, es = R.choice(CALL_SUMMARIES)
            db.add(CallReport(call_id=c.id, summary=summary if not missed else "Appel manqué.", caller_intent=intent if not missed else "autre",
                              outcome=outcome if not missed else "appel_manque", sentiment="positive" if ls > 60 else "neutral",
                              urgency=R.choice(["low", "medium", "high"]), lead_score=ls + R.randint(-8, 8) if not missed else 30,
                              customer_name=lead.name, callback_number=lead.phone, vehicle=lead.vehicle,
                              employee_score=None if missed else max(40, min(98, es + R.randint(-9, 9))),
                              employee_strengths=[] if missed else ["Accueil clair", "Questions pertinentes sur le véhicule"],
                              employee_improvements=[] if missed else ["Proposer un créneau précis"],
                              action_items=[] if missed else ["Envoyer le devis par email"], email_sent=True, email_sent_at=started + timedelta(minutes=3),
                              created_at=started + timedelta(minutes=3)))
        # ---------------------------------------------------------- website chats
        for k, (q, a) in enumerate([("Bonjour, combien coûte une batterie pour Prius 3 ?", "Une batterie reconditionnée pour Prius III est à partir de 1 290 €, mais une réparation par module coûte souvent 400 à 700 €. Voulez-vous réserver le diagnostic gratuit ?"),
                                    ("Vous intervenez à Villeurbanne ?", "Oui, nous intervenons à domicile à Villeurbanne. Quel est votre véhicule ?"),
                                    ("Ma Zoe perd de l'autonomie", "Un contrôle de santé de la batterie permettra de savoir si un équilibrage suffit. Puis-je avoir votre numéro pour qu'un conseiller vous rappelle ?")]):
            st = now - timedelta(days=k * 2 + 1, hours=3)
            c = CallSession(site=only_site or sites[k % len(sites)], call_sid=f"WEB-demo-{only_site or 'all'}-{k}", channel="web", from_number="web", status="completed", started_at=st,
                            ended_at=st + timedelta(minutes=4), duration_seconds=240, turns=2)
            db.add(c)
            db.flush()
            db.add(CallMessage(call_id=c.id, role="agent", content="Bonjour et bienvenue chez VoltCare ! Comment puis-je vous aider ?", created_at=st))
            db.add(CallMessage(call_id=c.id, role="caller", content=q, created_at=st + timedelta(seconds=20)))
            db.add(CallMessage(call_id=c.id, role="agent", content=a, created_at=st + timedelta(seconds=25)))
            db.add(CallReport(call_id=c.id, summary=q, caller_intent="devis" if k == 0 else "information", outcome="a_rappeler",
                              lead_score=60 - k * 8, email_sent=True))
        # ---------------------------------------------------------- calendar (this week and next)
        monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        kinds = [("diagnostic", "Diagnostic"), ("reparation", "Réparation"), ("pose", "Pose batterie"), ("rappel", "Rappel client")]
        for d in range(0, 12):
            day = monday + timedelta(days=d)
            for _ in range(R.randint(1, 2) if only_site else R.randint(2, 4)):
                lead = R.choice(leads)
                kind, label = R.choice(kinds)
                h = R.choice([8, 9, 10, 11, 14, 15, 16, 17])
                start = day.replace(hour=h, minute=R.choice([0, 30]))
                db.add(Appointment(site=lead.site, lead_id=lead.id, title=f"{label} – {lead.name}", kind=kind, start=start,
                                   end=start + timedelta(minutes=30 if kind == "rappel" else 60 if kind == "diagnostic" else 120),
                                   location="Atelier Lyon 7e" if kind != "pose" else lead.city, notes=lead.vehicle,
                                   done=start < now))
        # ---------------------------------------------------------- inbox
        for k, (subj, body) in enumerate(INBOX[:4] if only_site else INBOX):
            lead = leads[k * 3 % len(leads)]
            at = now - timedelta(days=k // 2, hours=R.randint(1, 9))
            crm.log_mail(db, direction="in", to=company["email"], from_addr=f"{lead.name} <{lead.email}>", subject=subj,
                         body_text=body, body_html=f"<p>{body}</p><p>{lead.name}<br>{lead.phone}</p>", lead=lead, at=at)
            crm.add_event(db, lead, "email_in", f"Email reçu : {subj}", body, at=at)
        db.execute(MailMessage.__table__.update().where(MailMessage.direction == "in", MailMessage.created_at < now - timedelta(days=2),
                                                         MailMessage.site == only_site if only_site else MailMessage.id > 0).values(read=True))
        # ---------------------------------------------------------- expenses
        for m in range(5, -1, -1):
            month = (now.replace(day=1) - timedelta(days=30 * m)).replace(day=5)
            if month > now:
                continue
            on = lambda d: month.replace(day=d) if month.replace(day=d) < now else month
            if not only_site:  # costs shared by every website
                db.add(Expense(site="", label="Loyer de l'atelier", category="loyer", amount=1450, date=month))
                db.add(Expense(site="", label="Salaires et charges", category="salaires", amount=4900, date=on(28)))
            for s_ in ([only_site] if only_site else sites):
                db.add(Expense(site=s_, label=f"Publicité en ligne – {get_settings().sites.get(s_, s_)}", category="marketing",
                               amount=R.randint(250, 600) if only_site else R.randint(200, 450), date=on(10)))
            for _ in range(R.randint(1, 3)):
                db.add(Expense(site=only_site or R.choice(sites), category="pieces", amount=R.randint(400, 1400), date=month + timedelta(days=R.randint(0, 20)),
                               label=R.choice(["Lot de modules NiMH testés", "Batteries reconditionnées (stock)", "Batteries 12 V AGM", "Câbles et connecteurs HT"])))
            if m % 3 == 0 and not only_site:
                db.add(Expense(site="", label="Outillage habilité haute tension", category="outillage", amount=R.randint(300, 1200), date=month + timedelta(days=12)))
        db.commit()
        print(f"Demo data{' for ' + only_site if only_site else ''}: {len(leads)} leads, {len(new_docs)} quotes/invoices, "
              f"{db.scalar(select(func.count(Appointment.id)).where(Appointment.site == only_site if only_site else Appointment.id > 0))} appointments, "
              f"{db.scalar(select(func.count(MailMessage.id)).where(MailMessage.site == only_site if only_site else MailMessage.id > 0))} emails.")
    finally:
        db.close()


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Add realistic demo activity to the CRM.")
    ap.add_argument("--site", help="add data for this website only (slug from SITES)")
    ap.add_argument("--leads", type=int, help="number of clients to create")
    a = ap.parse_args()
    run(a.site, a.leads)
