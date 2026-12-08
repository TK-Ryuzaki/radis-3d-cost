from __future__ import annotations

import math
from copy import deepcopy
from typing import Any


def prepare_calculation_inputs(payload: dict[str, Any], state: dict[str, Any], *, allow_saved_vat: bool = False) -> dict[str, Any]:
    """Replace client-controlled configuration with the saved server settings."""
    if not isinstance(payload, dict):
        raise ValueError("Données de calcul invalides.")

    settings = state.get("app_settings", {})
    machines = state.get("machines", {})
    machine_name = str(payload.get("machine_name") or "").strip()
    machine = machines.get(machine_name) if isinstance(machines, dict) else None
    if not machine_name or not isinstance(machine, dict):
        raise ValueError("Sélectionnez une machine configurée dans les paramètres.")

    currency = str(settings.get("currency") or "EUR").upper()
    rates = state.get("currency_rates", {}).get("rates", {"EUR": 1.0})
    try:
        exchange_rate = float(rates.get(currency, 1.0 if currency == "EUR" else 0))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Le taux de change de la devise sélectionnée est invalide.") from exc
    if not math.isfinite(exchange_rate) or exchange_rate <= 0:
        raise ValueError("Le taux de change de la devise sélectionnée est indisponible.")

    def configured_number(key: str, default: float = 0.0) -> float:
        try:
            value = float(machine.get(key, default))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Paramètre machine invalide : {key}.") from exc
        if not math.isfinite(value) or value < 0 or value > 1_000_000_000:
            raise ValueError(f"Paramètre machine invalide : {key}.")
        return value

    clean = deepcopy(payload)
    clean["machine_name"] = machine_name
    clean["machine"] = {
        "power_w": configured_number("power_w"),
        "purchase_eur": configured_number("purchase_eur") * exchange_rate,
        "life_hours": max(1.0, configured_number("life_hours", 1.0)),
        "maintenance_eur_h": configured_number("maintenance_eur_h") * exchange_rate,
    }
    clean["currency"] = currency
    clean["exchange_rate"] = exchange_rate
    clean["language"] = str(settings.get("language") or "fr")

    labor_rate = settings.get("default_labor_eur_h", 0)
    try:
        labor_rate = float(labor_rate)
    except (TypeError, ValueError) as exc:
        raise ValueError("Le tarif de main-d’œuvre configuré est invalide.") from exc
    if not math.isfinite(labor_rate) or labor_rate < 0 or labor_rate > 1_000_000:
        raise ValueError("Le tarif de main-d’œuvre configuré est invalide.")
    clean["labor_eur_h"] = labor_rate * exchange_rate

    vat_choice = str(payload.get("vat_choice") or "default")
    allowed_vat_choices = {"default", "zero"} | ({"saved"} if allow_saved_vat else set())
    if vat_choice not in allowed_vat_choices:
        raise ValueError("Choisissez la TVA configurée ou 0 %.")
    vat_regime = str(settings.get("vat_regime") or "standard")
    if vat_regime in {"be_small_business", "fr_franchise_base"} and vat_choice != "saved":
        # A small-business VAT exemption does not permit the normal configured
        # rate to be applied to new quotes.
        vat_choice = "zero"
    try:
        default_vat = float(settings.get("default_vat", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("Le taux de TVA configuré est invalide.") from exc
    if not math.isfinite(default_vat) or not 0 <= default_vat <= 100:
        raise ValueError("Le taux de TVA configuré est invalide.")
    clean["vat_choice"] = vat_choice
    if vat_choice == "saved":
        try:
            saved_vat = float(payload.get("vat_rate"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Le taux de TVA enregistré dans le devis est invalide.") from exc
        if not math.isfinite(saved_vat) or not 0 <= saved_vat <= 1:
            raise ValueError("Le taux de TVA enregistré dans le devis est invalide.")
        clean["vat_rate"] = saved_vat
    else:
        clean["vat_rate"] = 0.0 if vat_choice == "zero" else default_vat / 100

    region = str(payload.get("region") or settings.get("electricity_default_region") or "")
    tariff_id = str(payload.get("tariff_id") or "")
    if not tariff_id and region.startswith("tariff:"):
        tariff_id = region.partition(":")[2]
    if tariff_id:
        tariff = next((item for item in state.get("manual_tariffs", [])
                       if isinstance(item, dict) and str(item.get("id") or "") == tariff_id), None)
        if not tariff:
            raise ValueError("Le tarif électrique sélectionné n’existe plus.")
        try:
            electricity_rate = float(tariff["price_eur_kwh"]) * exchange_rate
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Le tarif électrique configuré est invalide.") from exc
    elif region in {"Personnel", "Personal", "Custom", "Custom rate"}:
        try:
            personal_rate = settings.get("electricity_personal_rate_eur_kwh")
            if personal_rate is None:
                raise ValueError("missing personal rate")
            electricity_rate = float(personal_rate) * exchange_rate
        except (TypeError, ValueError) as exc:
            raise ValueError("Configurez le tarif électrique personnel dans les paramètres.") from exc
    else:
        regional_rates = state.get("electricity", {}).get("rates", {})
        try:
            electricity_rate = float(regional_rates[region]) * exchange_rate
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Choisissez un tarif électrique configuré ou un tarif personnel.") from exc
    if not math.isfinite(electricity_rate) or not 0 <= electricity_rate <= 1_000_000:
        raise ValueError("Le tarif électrique doit être un nombre positif valide.")
    clean["electricity_rate"] = electricity_rate

    try:
        failure_rate = float(payload.get("failure_rate", float(settings.get("default_failure_rate", 0)) / 100))
    except (TypeError, ValueError) as exc:
        raise ValueError("Le taux d’échec est invalide.") from exc
    if not math.isfinite(failure_rate) or not 0 <= failure_rate <= 0.99:
        raise ValueError("Le taux d’échec doit être compris entre 0 et 99 %.")
    clean["failure_rate"] = failure_rate
    return clean


def calculate(payload: dict[str, Any]) -> dict[str, Any]:
    def number(value: Any, default: float = 0) -> float:
        result = float(default if value is None else value)
        if not math.isfinite(result) or abs(result) > 1_000_000_000:
            raise ValueError("Valeur numérique invalide ou trop grande.")
        return result

    machine = payload.get("machine", {})
    if len(payload.get("materials", [])) > 64 or len(payload.get("other_fees", [])) > 100:
        raise ValueError("Trop de lignes dans le devis.")
    for line in payload.get("materials", []):
        if any(len(str(line.get(key, ""))) > 300 for key in ("product", "brand", "color", "format", "sku")):
            raise ValueError("Le libellé d’une matière est trop long.")
    for fee in payload.get("other_fees", []):
        if len(str(fee.get("name", ""))) > 200:
            raise ValueError("Le nom d’un frais est trop long.")
        if len(str(fee.get("description") or "")) > 500:
            raise ValueError("La description d’un frais est trop longue.")
    quantity = max(1, int(number(payload.get("quantity", 1))))
    hours = max(0.0, number(payload.get("hours", 0))) + max(0.0, number(payload.get("minutes", 0))) / 60
    power_w = max(0.0, number(machine.get("power_w", 0)))
    kwh_rate = max(0.0, number(payload.get("electricity_rate", 0)))
    materials = []
    material_cost = 0.0
    material_grams = 0.0
    for line in payload.get("materials", []):
        grams = max(0.0, number(line.get("model_g", 0))) + max(0.0, number(line.get("support_g", 0)))
        price_kg = max(0.0, number(line.get("price_eur_kg", 0)))
        cost = grams * price_kg / 1000
        material_grams += grams
        material_cost += cost
        if line.get("product") or grams:
            materials.append({**line, "grams": grams, "cost": round(cost, 4)})

    electricity = hours * power_w / 1000 * kwh_rate
    depreciation = hours * max(0.0, number(machine.get("purchase_eur", 0))) / max(1.0, number(machine.get("life_hours", 1), 1))
    maintenance = hours * max(0.0, number(machine.get("maintenance_eur_h", 0)))
    labor = max(0.0, number(payload.get("labor_minutes", 0))) / 60 * max(0.0, number(payload.get("labor_eur_h", 0)))
    other_fees = payload.get("other_fees", [])
    other = max(0.0, number(payload.get("other_eur", 0)))
    for fee in other_fees:
        price = max(0.0, number(fee.get("price_eur", 0)))
        fee_quantity = max(0.0, number(fee.get("quantity", 1), 1))
        other += price * fee_quantity
    failure_rate = min(0.999, max(0.0, number(payload.get("failure_rate", 0))))
    failure = (material_cost + electricity + depreciation + maintenance) * failure_rate / (1 - failure_rate) if failure_rate else 0
    total = material_cost + electricity + depreciation + maintenance + labor + other + failure
    markup = max(0.0, number(payload.get("markup_rate", 0)))
    vat = max(0.0, number(payload.get("vat_rate", 0)))
    cost_each = total / quantity
    sale_ht_each = cost_each * (1 + markup)
    sale_ttc_each = sale_ht_each * (1 + vat)
    sale_ht_total = sale_ht_each * quantity
    sale_ttc_total = sale_ttc_each * quantity
    decimals = 0 if payload.get("currency") == "JPY" else 2
    rounded_ht_total = round(sale_ht_total, decimals)
    rounded_ttc_total = round(sale_ttc_total, decimals)
    return {
        "materials": materials,
        "material_grams": round(material_grams, 2),
        "material": round(material_cost, decimals),
        "electricity": round(electricity, decimals),
        "depreciation": round(depreciation, decimals),
        "maintenance": round(maintenance, decimals),
        "labor": round(labor, decimals),
        "other": round(other, decimals),
        "failure": round(failure, decimals),
        "total": round(total, decimals),
        "cost_each": round(cost_each, decimals),
        "sale_ht_each": round(sale_ht_each, decimals),
        "sale_ttc_each": round(sale_ttc_each, decimals),
        "sale_ht_total": rounded_ht_total,
        "sale_vat_total": round(max(0.0, rounded_ttc_total - rounded_ht_total), decimals),
        "sale_ttc_total": rounded_ttc_total,
        "hours": round(hours, 3),
    }


def sale_totals(calculation: dict[str, Any], inputs: dict[str, Any], currency: str = "EUR") -> tuple[float, float, float]:
    """Return lot-level HT, VAT and TTC, including compatible fallbacks for old documents."""
    calculation = calculation if isinstance(calculation, dict) else {}
    inputs = inputs if isinstance(inputs, dict) else {}
    try:
        quantity = max(1.0, float(inputs.get("quantity") or 1))
    except (TypeError, ValueError):
        quantity = 1.0
    gross_value = calculation.get("sale_ttc_total")
    if gross_value is None:
        try:
            gross_value = float(calculation.get("sale_ttc_each") or 0) * quantity
        except (TypeError, ValueError):
            gross_value = 0
    try:
        gross = float(gross_value or 0)
    except (TypeError, ValueError):
        gross = 0.0

    ht_value = calculation.get("sale_ht_total")
    if ht_value is not None:
        try:
            amount_ht = float(ht_value or 0)
        except (TypeError, ValueError):
            amount_ht = 0.0
    else:
        try:
            vat_rate = max(0.0, float(inputs.get("vat_rate") or 0))
        except (TypeError, ValueError):
            vat_rate = 0.0
        if gross > 0:
            amount_ht = gross / (1 + vat_rate)
        else:
            try:
                amount_ht = float(calculation.get("sale_ht_each") or 0) * quantity
            except (TypeError, ValueError):
                amount_ht = gross

    vat_value = calculation.get("sale_vat_total")
    if vat_value is not None:
        try:
            vat = max(0.0, float(vat_value or 0))
        except (TypeError, ValueError):
            vat = max(0.0, gross - amount_ht)
    else:
        vat = max(0.0, gross - amount_ht)

    decimals = 0 if str(currency).upper() == "JPY" else 2
    return round(amount_ht, decimals), round(vat, decimals), round(gross, decimals)
