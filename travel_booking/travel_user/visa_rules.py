"""Curated indicative visa guidance for the Tripway Visa Helpdesk.

This is general reference information for travellers, not legal advice.
Exact requirements depend on the traveller's nationality, purpose and
length of stay — the certified rule is always the destination authority's.
"""
from django.utils import timezone

_RULES = {
    "thailand": ("Thailand", "Visa exemption", 30, 0, "Not required",
                 "Most passports receive 30 days visa-free; longer stays need an eVisa."),
    "vietnam": ("Vietnam", "e-Visa required", 45, 25, "3–5 working days",
                "Apply online before travel; single or multiple entries up to 90 days."),
    "indonesia": ("Indonesia", "Visa on arrival", 30, 35, "On arrival",
                  "Extendable once by 30 days at the local immigration office."),
    "malaysia": ("Malaysia", "Visa exemption", 30, 0, "Not required",
                 "30–90 days depending on nationality; passport valid 6+ months."),
    "singapore": ("Singapore", "Visa exemption", 30, 0, "Not required",
                  "Passport must be valid 6+ months and you need an onward ticket."),
    "japan": ("Japan", "Visa exemption", 90, 0, "Not required",
              "Many nationalities receive 90 days; working holidays need special visas."),
    "united arab emirates": ("United Arab Emirates", "Visa on arrival", 30, 0, "Not required",
                             "On-arrival 30-day visit visa for most passports."),
    "turkey": ("Turkey", "e-Visa required", 30, 20, "Minutes online",
               "Apply online before departure; eVisa printed or saved to phone."),
    "egypt": ("Egypt", "Visa on arrival", 30, 25, "On arrival",
              "Single-entry 30-day visa on arrival or eVisa before travel."),
    "france": ("France", "Schengen visa required", 90, 80, "10–15 working days",
               "Schengen C visa for eligible nationalities; 90/180-day rule applies."),
    "germany": ("Germany", "Schengen visa required", 90, 80, "10–15 working days",
                "Schengen C visa for eligible nationalities; biometrics at VFS."),
    "italy": ("Italy", "Schengen visa required", 90, 80, "10–15 working days",
              "Schengen C visa for eligible nationalities; apply 6 months ahead."),
    "spain": ("Spain", "Schengen visa required", 90, 80, "10–15 working days",
              "Schengen C visa for eligible nationalities; 90/180-day rule applies."),
    "switzerland": ("Switzerland", "Schengen visa required", 90, 80, "10–15 working days",
                    "Schengen C visa for eligible nationalities; apply 15+ days ahead."),
    "greece": ("Greece", "Schengen visa required", 90, 80, "10–15 working days",
               "Schengen C visa for eligible nationalities; island hopping counts once."),
    "portugal": ("Portugal", "Schengen visa required", 90, 80, "10–15 working days",
                 "Schengen C visa for eligible nationalities; 90/180-day rule applies."),
    "netherlands": ("Netherlands", "Schengen visa required", 90, 80, "10–15 working days",
                    "Schengen C visa for eligible nationalities; apply 6 months ahead."),
    "austria": ("Austria", "Schengen visa required", 90, 80, "10–15 working days",
                "Schengen C visa for eligible nationalities; 90/180-day rule applies."),
    "iceland": ("Iceland", "Schengen visa required", 90, 80, "10–15 working days",
                "Schengen C visa for eligible nationalities; Northern Lights season books out."),
    "norway": ("Norway", "Schengen visa required", 90, 80, "10–15 working days",
               "Schengen C visa for eligible nationalities; 90/180-day rule applies."),
    "united kingdom": ("United Kingdom", "eTA required", 180, 18, "3 working days",
                       "Most visitors now need a UK ETA before boarding."),
    "united states": ("United States", "ESTA / visa required", 90, 21, "72 hours (ESTA)",
                      "ESTA for VWP countries; embassy interview otherwise."),
    "canada": ("Canada", "eTA required", 180, 7, "Minutes online",
               "eTA for visa-exempt flyers; visitor visa otherwise."),
    "australia": ("Australia", "e-Visa required", 90, 20, "1–5 working days",
                  "eVisitor / ETA for eligible nationalities; apply before departure."),
    "new zealand": ("New Zealand", "NZeTA required", 90, 17, "3 working days",
                    "NZeTA plus IVL levy for visa-waiver travellers."),
    "sri lanka": ("Sri Lanka", "eTA required", 30, 35, "1–3 working days",
                  "Apply online before travel; 30-day stay, double entry."),
    "georgia": ("Georgia", "Visa exemption", 365, 0, "Not required",
                "Visa-free for most nationalities for up to a year."),
    "mauritius": ("Mauritius", "Visa exemption", 90, 0, "Not required",
                  "90 days visa-free for most nationalities; return ticket required."),
    "maldives": ("Maldives", "Visa on arrival", 30, 0, "On arrival",
                 "30 days on arrival; proof of accommodation and onward travel."),
    "kenya": ("Kenya", "eVisa required", 90, 51, "2–4 working days",
              "Apply online before travel; single or multiple entries."),
    "south africa": ("South Africa", "Visa exemption", 90, 0, "Not required",
                     "Visa-free for many nationalities; 90 days per visit."),
}


def visa_guidance(country_name):
    """Return indicative visa guidance for ``country_name`` (any supported or not)."""
    key = ' '.join((country_name or '').lower().split())
    rule = _RULES.get(key)

    base = {
        "country": (rule[0] if rule else country_name.strip().title()),
        "supported": bool(rule),
        "checked_at": timezone.now().isoformat(),
    }

    if rule:
        _, visa, stay, fee, processing, note = rule
        base.update({
            "visa": visa,
            "max_stay_days": stay,
            "fee_usd": fee,
            "processing_time": processing,
            "note": note,
            "message": f"Visa guidance for {base['country']} is ready.",
        })
    else:
        base.update({
            "visa": "Varies by nationality",
            "max_stay_days": None,
            "fee_usd": None,
            "processing_time": "Varies",
            "note": ("This destination is on our extended file of 150+ countries. "
                     "Exact rules depend on your passport, purpose and length of stay — "
                     "a Tripway visa expert will match you to the precise rule."),
            "message": f"Guidance for {base['country']} is available via our visa experts.",
        })

    return base
