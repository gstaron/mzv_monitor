#!/usr/bin/env python3
"""
MZV.sk Reservation Slot Monitor
================================
Monitoruje voľné konzulárne termíny na MZV.sk (Praha - ČR)
pre službu "Vydávanie občianskeho preukazu v zahraničí".

Flow:
  1. Sonda: prejde formulár so sondovacími údajmi → skontroluje kalendár
  2. Ak nájde termíny → ntfy notifikácia "termíny nájdené"
  3. Reálna rezervácia (iba ak --reserve): prejde znova s tvojimi údajmi z config.json
  4. Po rezervácii → ntfy notifikácia "rezervácia hotová na dátum/čas"

Konfigurácia:
  Uprav config.json (vytvorí sa automaticky pri prvom spustení).

Spustenie:
  python mzv_monitor.py                          # jednorazová kontrola (bez rezervácie)
  python mzv_monitor.py --reserve                # kontrola + rezervácia pri nájdení
  python mzv_monitor.py --loop                   # slučka (300s interval)
  python mzv_monitor.py --loop --interval 180
  python mzv_monitor.py --max-slots 5            # zobraziť max 5 termínov v notifikácii
  python mzv_monitor.py --headless               # headless (pozor: Cloudflare!)
  python mzv_monitor.py --config my_config.json  # vlastný config súbor
"""

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

try:
    import undetected_chromedriver as uc
except ImportError:
    print("❌ Chýba 'undetected-chromedriver':")
    print("   pip install undetected-chromedriver selenium")
    sys.exit(1)

from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException, NoSuchElementException, WebDriverException
)

# ============================================================================
# TECHNICKÁ KONFIGURÁCIA
# ============================================================================
CONFIG = {
    "start_url": "https://www.mzv.sk/sk/web/sk/submission-application?eGovCode=OP",
    "zu_value": "ZUC000052",          # Veľvyslanectvo SR v Prahe
    "max_months": 6,
    "check_interval": 300,
    "cf_wait_timeout": 300,
    "page_load_wait": 15,
    "debug_dir": "debug",
    "chrome_profile_dir": os.path.expanduser("~/.mzv_monitor_chrome_profile"),
}

# Sondovacie údaje — predvolené hodnoty z README (len pre kontrolu kalendára, bez rezervácie)
DEFAULT_PROBE_CREDENTIALS = {
    "meno": "Milan",
    "priezvisko": "Trnavský",
    "telefon": "+420700000000",
    "email": "milan.trnavsky@gmail.com",
    "adresa": "Testovacia 1, Praha 1",
}

# Portlet namespace prefix
NS = "_sk_mzv_portal_eform_portlet_SubmissionApplicationPortlet_INSTANCE_TDbMiHy7DMN1_"

# AJAX endpoint pre kalendár
CALENDAR_AJAX_BASE = (
    "https://www.mzv.sk/sk/reservation?"
    "p_p_id=sk_mzv_portal_reservation_portlet_ReservationPortlet_INSTANCE_FjQ2z6wwqKjC"
    "&p_p_lifecycle=2&p_p_state=normal&p_p_mode=view"
    "&p_p_resource_id=%2FgetDaysOfMonth"
    "&p_p_cacheability=cacheLevelPage"
    "&_sk_mzv_portal_reservation_portlet_ReservationPortlet_INSTANCE_FjQ2z6wwqKjC_purposeOfVisitCode=null"
    "&_sk_mzv_portal_reservation_portlet_ReservationPortlet_INSTANCE_FjQ2z6wwqKjC_eformUuid=332f8829-cf14-49ba-b303-677b2950f8f1"
    "&_sk_mzv_portal_reservation_portlet_ReservationPortlet_INSTANCE_FjQ2z6wwqKjC_authorityCode=null"
)
CAL_NS = "_sk_mzv_portal_reservation_portlet_ReservationPortlet_INSTANCE_FjQ2z6wwqKjC_"

MONTH_NAMES = {
    0: "Január", 1: "Február", 2: "Marec", 3: "Apríl",
    4: "Máj", 5: "Jún", 6: "Júl", 7: "August",
    8: "September", 9: "Október", 10: "November", 11: "December",
}
MONTH_NUM = {v: k + 1 for k, v in MONTH_NAMES.items()}

# ============================================================================
# LOGGING
# ============================================================================
logging.logAsyncioTasks = False  # fix segfault on Python 3.12 + undetected_chromedriver
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("mzv")

# ============================================================================
# USER CONFIG (config.json)
# ============================================================================
USER_CONFIG_TEMPLATE = {
    "ntfy_topic": "your-unique-topic-here",
    "meno": "Meno",
    "priezvisko": "Priezvisko",
    "telefon": "+421000000000",
    "email": "email@example.com",
    "adresa": "Ulica 1, Mesto",
}


def load_user_config(config_file=None):
    if config_file is None:
        config_file = Path(__file__).parent / "config.json"
    config_path = Path(config_file)
    if not config_path.exists():
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(USER_CONFIG_TEMPLATE, f, indent=2, ensure_ascii=False)
        log.error(f"❌ Vytvorený config.json — vyplň svoje údaje: {config_path}")
        sys.exit(1)
    with open(config_path, encoding="utf-8") as f:
        cfg = json.load(f)
    missing = [k for k in USER_CONFIG_TEMPLATE if k not in cfg]
    if missing:
        log.error(f"❌ config.json chýbajú polia: {missing}")
        sys.exit(1)
    if cfg["ntfy_topic"] == USER_CONFIG_TEMPLATE["ntfy_topic"]:
        log.error("❌ Zmeň ntfy_topic v config.json na svoj unikátny reťazec!")
        sys.exit(1)
    return cfg


# ============================================================================
# PURE HELPERS (testable without browser)
# ============================================================================

def slot_sort_key(s):
    """Vráti (rok, mesiac, deň) pre zoradenie termínov."""
    m = re.match(r'(\d+)\.\s+(\w+)\s+(\d+)', s)
    if not m:
        return (9999, 99, 99)
    return (int(m.group(3)), MONTH_NUM.get(m.group(2), 99), int(m.group(1)))


def parse_calendar_data(calendar_dict, month_name, year):
    """
    Parsuje slovník zo AJAX odpovede a vracia zoznam reťazcov termínov.

    Args:
        calendar_dict: dict napr. {"1": 0, "15": 3, "20": 1}
        month_name: napr. "Február"
        year: napr. 2026

    Returns:
        list of strings, napr. ["15. Február 2026 (3 miest)", "20. Február 2026 (1 miest)"]
    """
    slots = []
    for day_str, count in calendar_dict.items():
        if isinstance(count, (int, float)) and count > 0:
            slots.append(f"{day_str}. {month_name} {year} ({int(count)} miest)")
    return slots


def build_notification_message(slots, max_slots=3):
    """
    Zostaví text ntfy notifikácie zo zoznamu termínov.

    Args:
        slots: list of slot strings
        max_slots: max počet termínov v správe (default 3)

    Returns:
        (title, message) tuple
    """
    limited = sorted(slots, key=slot_sort_key)[:max_slots]
    extra = len(slots) - len(limited)
    lines = [f"• {s}" for s in limited]
    if extra > 0:
        lines.append(f"... a {extra} ďalších")
    message = "Voľné termíny na MZV Praha:\n" + "\n".join(lines)
    return "🎉 TERMÍNY NÁJDENÉ!", message


# ============================================================================
# BROWSER HELPERS
# ============================================================================

def save_debug(driver, name):
    d = Path(CONFIG["debug_dir"])
    d.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    fn = f"{ts}_{name}"
    try:
        driver.save_screenshot(str(d / f"{fn}.png"))
        with open(d / f"{fn}.html", "w", encoding="utf-8") as f:
            f.write(driver.page_source)
        log.debug(f"📸 Debug: {fn}")
    except Exception as e:
        log.warning(f"Debug snapshot failed: {e}")


def notify(user_config, title, message, priority="default"):
    topic = user_config["ntfy_topic"]
    url = f"https://ntfy.sh/{topic}"
    try:
        req = urllib.request.Request(
            url,
            data=message.encode("utf-8"),
            headers={
                "Title": title.encode("utf-8"),
                "Priority": priority,
                "Tags": "calendar,flag-sk",
            },
            method="POST",
        )
        urllib.request.urlopen(req, timeout=10)
        log.info(f"🔔 Notifikácia odoslaná: {title}")
    except Exception as e:
        log.error(f"❌ ntfy chyba: {e}")


def is_cloudflare_challenge(driver):
    try:
        src = driver.page_source.lower()
        return (
            "performing security verification" in src
            or "verify you are human" in src
            or "challenges.cloudflare.com" in src
            or "cf-challenge" in src
        )
    except Exception:
        return False


def wait_for_cloudflare(driver, user_config, timeout=None):
    if timeout is None:
        timeout = CONFIG["cf_wait_timeout"]
    if not is_cloudflare_challenge(driver):
        return True
    log.warning("🛡️  CLOUDFLARE TURNSTILE DETEKOVANÝ!")
    log.warning(f"   → Manuálne klikni 'Verify you are human' v okne prehliadača")
    log.warning(f"   → Čakám max {timeout}s...")
    notify(user_config,
        "🛡️ MZV Monitor: Cloudflare!",
        f"Otvor Chrome a klikni 'Verify you are human'. Čakám max {timeout}s.",
    )
    start = time.time()
    while time.time() - start < timeout:
        if not is_cloudflare_challenge(driver):
            log.info("✅ Cloudflare vyriešený!")
            time.sleep(2)
            return True
        time.sleep(2)
    log.error(f"❌ Cloudflare timeout ({timeout}s).")
    return False


# ============================================================================
# BROWSER
# ============================================================================

def create_browser(headless=False):
    profile_dir = CONFIG["chrome_profile_dir"]
    os.makedirs(profile_dir, exist_ok=True)
    log.info(f"Chrome profil: {profile_dir}")
    options = uc.ChromeOptions()
    options.add_argument(f"--user-data-dir={profile_dir}")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--window-size=1280,900")
    options.add_argument("--lang=sk-SK")
    if headless:
        options.add_argument("--headless=new")
        log.warning("⚠️  Headless mód — Cloudflare ho pravdepodobne zablokuje!")
    chrome_bin = os.getenv("CHROME_BIN")
    kwargs = {"options": options}
    if chrome_bin:
        kwargs["browser_executable_path"] = chrome_bin
    driver = uc.Chrome(**kwargs)
    driver.set_page_load_timeout(60)
    return driver


# ============================================================================
# KROK 1: VSTUPNÁ STRÁNKA
# ============================================================================

def step1_click_reservation_button(driver, user_config):
    log.info("📄 Krok 1: Načítavam vstupnú stránku...")
    driver.get(CONFIG["start_url"])
    time.sleep(3)
    if not wait_for_cloudflare(driver, user_config):
        return False
    try:
        driver.execute_script("localStorage.setItem('cookieBannerAccepted', 'all');")
    except Exception:
        pass
    wait = WebDriverWait(driver, CONFIG["page_load_wait"])
    try:
        btn = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, "button.mzv-sa-btn-reservation")))
        log.info("   Klikám na 'Rezervácia stretnutia'...")
        driver.execute_script("arguments[0].click();", btn)
        time.sleep(3)
        return True
    except TimeoutException:
        try:
            for b in driver.find_elements(By.TAG_NAME, "button"):
                if "Rezervácia" in b.text and "bez" in b.text:
                    driver.execute_script("arguments[0].click();", b)
                    time.sleep(3)
                    return True
        except Exception:
            pass
        log.error("❌ Nenašiel som tlačidlo 'Rezervácia stretnutia'")
        save_debug(driver, "step1_FAIL")
        return False


# ============================================================================
# KROK 2: FORMULÁR
# ============================================================================

def step2_fill_and_submit_form(driver, credentials, user_config):
    log.info(f"📝 Krok 2: Vypĺňam formulár ({credentials['meno']} {credentials['priezvisko']})...")
    if not wait_for_cloudflare(driver, user_config):
        return False
    wait = WebDriverWait(driver, CONFIG["page_load_wait"])
    try:
        name_input = wait.until(EC.presence_of_element_located((By.ID, f"{NS}name")))
    except TimeoutException:
        log.error("❌ Formulár sa nenačítal")
        save_debug(driver, "step2_form_not_loaded")
        return False
    try:
        Select(driver.find_element(By.ID, f"{NS}zuType")).select_by_value(CONFIG["zu_value"])
        name_input.clear()
        name_input.send_keys(credentials["meno"])
        surname = driver.find_element(By.ID, f"{NS}surname")
        surname.clear()
        surname.send_keys(credentials["priezvisko"])
        Select(driver.find_element(By.ID, f"{NS}phoneType")).select_by_value("TYPTLFC000002")
        phone = driver.find_element(By.ID, f"{NS}phone")
        phone.clear()
        phone.send_keys(credentials["telefon"])
        email = driver.find_element(By.ID, f"{NS}email")
        email.clear()
        email.send_keys(credentials["email"])
        address = driver.find_element(By.ID, f"{NS}address")
        address.clear()
        address.send_keys(credentials["adresa"])
        log.info("   Formulár vyplnený. Odosielam...")
        driver.execute_script("arguments[0].click();",
            driver.find_element(By.CSS_SELECTOR, "button.mzv-sa-submit-button"))
        time.sleep(5)
        if not wait_for_cloudflare(driver, user_config):
            return False
        return True
    except Exception as e:
        log.error(f"❌ Chyba pri vypĺňaní formulára: {e}")
        save_debug(driver, "step2_FAIL")
        return False


# ============================================================================
# KROK 3: KALENDÁR (AJAX)
# ============================================================================

def step3_check_calendar_ajax(driver, max_months=None):
    log.info("📅 Krok 3: Kontrolujem kalendár cez AJAX...")
    if max_months is None:
        max_months = CONFIG["max_months"]
    time.sleep(3)
    save_debug(driver, "step3_calendar_page")
    now = datetime.now()
    found_slots = []
    for i in range(max_months):
        year = now.year + (now.month - 1 + i) // 12
        month = (now.month - 1 + i) % 12
        month_name = MONTH_NAMES.get(month, str(month + 1))
        log.info(f"   Kontrolujem {month_name} {year}...")
        ajax_url = f"{CALENDAR_AJAX_BASE}&{CAL_NS}year={year}&{CAL_NS}month={month}"
        try:
            result_json = driver.execute_script("""
                var xhr = new XMLHttpRequest();
                xhr.open('GET', arguments[0], false);
                xhr.send();
                return xhr.status === 200 ? xhr.responseText : JSON.stringify({error: 'HTTP ' + xhr.status});
            """, ajax_url)
        except Exception as e:
            log.warning(f"   ⚠️ XHR zlyhalo pre {month_name} {year}: {e}")
            continue
        if not result_json:
            continue
        try:
            data = json.loads(result_json)
        except (json.JSONDecodeError, TypeError):
            log.warning(f"   ⚠️ Neplatný JSON: {result_json[:100]}")
            continue
        if "error" in data:
            err = data["error"]
            log.warning(f"   ⚠️ Server: {err}")
            if err == "SESSION_NOT_FOUND":
                log.error("   Session vypršala")
                break
            continue
        calendar = data.get("calendar", {})
        month_slots = parse_calendar_data(calendar, month_name, year)
        if month_slots:
            for s in month_slots:
                log.info(f"   ✨ TERMÍN: {s}")
            found_slots.extend(month_slots)
        else:
            log.info(f"   {month_name} {year}: obsadené")
        time.sleep(0.5)
    return found_slots


def step3_check_calendar_html(driver):
    log.info("📅 Krok 3 (fallback HTML)...")
    found_slots = []
    for attempt in range(CONFIG["max_months"]):
        time.sleep(3)
        try:
            for day_el in driver.find_elements(By.CSS_SELECTOR, "div.esmzv_calendar__day__current_month"):
                m = re.match(r'(\d+)\s*\((\d+)\)', day_el.text.strip())
                if m and int(m.group(2)) > 0:
                    found_slots.append(f"{m.group(1)}. (offset +{attempt} mes.) — {m.group(2)} miest")
        except Exception as e:
            log.warning(f"   HTML parsing chyba: {e}")
        try:
            for nav in driver.find_elements(By.CSS_SELECTOR, "span.esmzv_calendar__navigation"):
                if "Nasledujúci" in nav.text:
                    driver.execute_script("arguments[0].click();", nav)
                    break
            else:
                break
        except Exception:
            break
    return found_slots


# ============================================================================
# KROK 4: REZERVÁCIA (prejde znova s reálnymi údajmi)
# ============================================================================

def step4_reserve_earliest_slot(driver, slots, user_config):
    """Vráti reťazec 'deň čas' ak rezervácia prebehla úspešne, inak None."""
    if not slots:
        return None

    earliest = min(slots, key=slot_sort_key)
    log.info(f"📅 Krok 4: Rezervujem najskorší termín: {earliest}")

    m = re.match(r'(\d+)\.\s+(\w+)\s+(\d+)', earliest)
    if not m:
        log.error(f"❌ Nepodarilo sa parsovať termín: {earliest}")
        return None
    target_day, target_month_name, target_year = int(m.group(1)), m.group(2), int(m.group(3))
    target_month_num = MONTH_NUM.get(target_month_name, 0)

    # Znovu prejsť celý flow so skutočnými údajmi
    if not step1_click_reservation_button(driver, user_config):
        return None
    if not step2_fill_and_submit_form(driver, user_config, user_config):
        return None

    time.sleep(3)
    save_debug(driver, "step4_calendar_real")

    # Navigovať na správny mesiac
    now = datetime.now()
    months_to_skip = (target_year - now.year) * 12 + (target_month_num - now.month)
    for _ in range(months_to_skip):
        try:
            next_btn = driver.find_element(By.LINK_TEXT, "Nasledujúci mesiac")
            driver.execute_script("arguments[0].click();", next_btn)
            time.sleep(2)
        except Exception as e:
            log.error(f"❌ Nepodarilo sa prejsť na ďalší mesiac: {e}")
            return None

    # Kliknúť na deň
    try:
        wait = WebDriverWait(driver, 10)
        aria_label = f"Dátum {target_day}. {target_month_num}. {target_year}"
        day_div = wait.until(EC.presence_of_element_located(
            (By.CSS_SELECTOR, f'div[aria-label="{aria_label}"].esmzv_calendar__day__allowed')
        ))
        driver.execute_script("arguments[0].click();", day_div.find_element(By.TAG_NAME, "a"))
        log.info(f"   Kliknuté na deň {target_day}. {target_month_name} {target_year}")
        time.sleep(3)
    except Exception as e:
        log.error(f"❌ Nepodarilo sa kliknúť na deň: {e}")
        save_debug(driver, "step4_day_FAIL")
        return None

    save_debug(driver, "step4_after_day_click")

    # Vybrať prvý dostupný časový slot
    selected_time = None
    try:
        time_slots = WebDriverWait(driver, 15).until(
            EC.presence_of_all_elements_located((By.CSS_SELECTOR, 'a[title="Dostupné"]'))
        )
        selected_time = time_slots[0].text
        log.info(f"   Vyberám časový slot: {selected_time}")
        driver.execute_script("arguments[0].click();", time_slots[0])
        time.sleep(4)
        save_debug(driver, "step4_after_time_select")
    except TimeoutException:
        log.info("   Žiadne časové sloty, pokračujem...")
        save_debug(driver, "step4_no_time_slots")

    # CAPTCHA
    captcha_img_path = str(Path(CONFIG["debug_dir"]) / "captcha_current.png")
    captcha_answer_path = str(Path(CONFIG["debug_dir"]) / "captcha_answer.txt")
    if os.path.exists(captcha_answer_path):
        os.remove(captcha_answer_path)

    try:
        captcha_img_el = driver.find_element(
            By.CSS_SELECTOR, "img[src*='captcha'], img[src*='CAPTCHA'], img[id*='captcha']"
        )
        captcha_img_el.screenshot(captcha_img_path)
        log.info(f"🔐 CAPTCHA uložená: {captcha_img_path}")
        log.info(f"   → Napíš znaky do: {captcha_answer_path}")
        log.info(f"   → Napr: echo 'AB12' > {captcha_answer_path}")
        log.info(f"   → Čakám max 5 minút...")
        notify(user_config,
            "🔐 MZV Monitor: CAPTCHA!",
            f"Zadaj CAPTCHA do súboru {captcha_answer_path}",
        )
        deadline = time.time() + 300
        captcha_text = None
        while time.time() < deadline:
            if os.path.exists(captcha_answer_path):
                with open(captcha_answer_path) as f:
                    captcha_text = f.read().strip()
                if captcha_text:
                    log.info(f"   CAPTCHA: '{captcha_text}'")
                    break
            time.sleep(2)
        if not captcha_text:
            log.error("❌ CAPTCHA timeout.")
            save_debug(driver, "step4_captcha_timeout")
            return None
        captcha_input = driver.find_element(
            By.CSS_SELECTOR,
            "input[id*='captcha'], input[name*='captcha'], input[placeholder*='znak'], input[placeholder*='obrázk']"
        )
        captcha_input.clear()
        captcha_input.send_keys(captcha_text)
        time.sleep(1)
    except NoSuchElementException:
        log.info("   CAPTCHA nenájdená, pokračujem...")

    # Potvrdiť
    for sel in ["button.mzv-sa-submit-button", "button[type='submit']", "input[type='submit']"]:
        try:
            btn = driver.find_element(By.CSS_SELECTOR, sel)
            if btn.is_displayed():
                log.info(f"   Klikám na potvrdenie...")
                driver.execute_script("arguments[0].click();", btn)
                time.sleep(4)
                save_debug(driver, "step4_after_confirm")
                reserved_info = f"{target_day}. {target_month_name} {target_year}"
                if selected_time:
                    reserved_info += f" o {selected_time}"
                log.info(f"✅ Rezervácia odoslaná: {reserved_info}")
                return reserved_info
        except NoSuchElementException:
            continue

    log.warning("⚠️ Potvrdzovacie tlačidlo nenájdené.")
    save_debug(driver, "step4_no_confirm_btn")
    return None


# ============================================================================
# HLAVNÝ CHECK CYKLUS
# ============================================================================

def run_check(driver, user_config, reserve=False, max_slots=3, probe_credentials=None, max_months=None):
    """
    Spustí jeden check cyklus.

    Args:
        driver: Selenium WebDriver
        user_config: dict s používateľskými údajmi
        reserve: ak True, pokúsi sa rezervovať termín (default: False)
        max_slots: max počet termínov v ntfy notifikácii (default: 3)
        probe_credentials: dict so sondovacími údajmi (default: DEFAULT_PROBE_CREDENTIALS)
        max_months: koľko mesiacov dopredu skontrolovať (default: CONFIG["max_months"])

    Returns:
        list of found slot strings, alebo None ak check zlyhal
    """
    if probe_credentials is None:
        probe_credentials = DEFAULT_PROBE_CREDENTIALS

    # --- SONDA: sondovacie údaje → len skontrolovať kalendár ---
    log.info("🔎 Sonda: kontrolujem dostupnosť termínov...")
    if not step1_click_reservation_button(driver, user_config):
        return None
    if not step2_fill_and_submit_form(driver, probe_credentials, user_config):
        return None
    try:
        slots = step3_check_calendar_ajax(driver, max_months=max_months)
    except Exception as e:
        log.warning(f"AJAX check zlyhal ({e}), skúšam HTML fallback...")
        slots = step3_check_calendar_html(driver)

    if not slots:
        return slots

    # Termíny nájdené — notifikácia
    title, message = build_notification_message(slots, max_slots=max_slots)
    notify(user_config, title, message, priority="urgent")

    if not reserve:
        log.info("ℹ️  Bez --reserve — rezervácia preskočená.")
        return slots

    # --- REZERVÁCIA: reálne údaje ---
    log.info("🔒 Rezervujem s reálnymi údajmi...")
    reserved = step4_reserve_earliest_slot(driver, slots, user_config)

    if reserved:
        notify(user_config,
            "✅ REZERVÁCIA HOTOVÁ!",
            f"Rezervácia potvrdená:\n{reserved}\n\nMeno: {user_config['meno']} {user_config['priezvisko']}",
            priority="urgent",
        )

    return slots


# ============================================================================
# MAIN
# ============================================================================

def build_arg_parser():
    parser = argparse.ArgumentParser(
        description="MZV.sk Reservation Slot Monitor",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    # Režim
    parser.add_argument("--loop", action="store_true",
                        help="Opakuj kontrolu v slučke")
    parser.add_argument("--interval", type=int, default=CONFIG["check_interval"],
                        help="Interval medzi kontrolami v sekundách")
    parser.add_argument("--reserve", action="store_true",
                        help="Ak sa nájde termín, pokús sa ho rezervovať (vyžaduje reálne údaje v config.json)")
    parser.add_argument("--headless", action="store_true",
                        help="Headless mód (pozor: Cloudflare ho pravdepodobne zablokuje)")
    parser.add_argument("--debug", action="store_true",
                        help="Zapnúť debug logovanie a screenshoty")

    # Konfigurácia
    parser.add_argument("--config", default=None, metavar="PATH",
                        help="Cesta ku konfiguračnému súboru (default: config.json vedľa skriptu)")
    parser.add_argument("--max-slots", type=int, default=3, metavar="N",
                        help="Max počet termínov v ntfy notifikácii")
    parser.add_argument("--max-months", type=int, default=CONFIG["max_months"], metavar="N",
                        help="Počet mesiacov dopredu na kontrolu")
    parser.add_argument("--cf-timeout", type=int, default=CONFIG["cf_wait_timeout"], metavar="SEC",
                        help="Max čas čakania na Cloudflare riešenie v sekundách")

    # Sondovacie údaje (fake credentials pre prvotný check)
    probe = parser.add_argument_group(
        "sondovacie údaje",
        "Falošné údaje použité len pre kontrolu kalendára (bez rezervácie). "
        "Predvolené hodnoty sú z README."
    )
    probe.add_argument("--probe-meno", default=DEFAULT_PROBE_CREDENTIALS["meno"],
                       help="Sondovacie meno")
    probe.add_argument("--probe-priezvisko", default=DEFAULT_PROBE_CREDENTIALS["priezvisko"],
                       help="Sondovacie priezvisko")
    probe.add_argument("--probe-telefon", default=DEFAULT_PROBE_CREDENTIALS["telefon"],
                       help="Sondovací telefón")
    probe.add_argument("--probe-email", default=DEFAULT_PROBE_CREDENTIALS["email"],
                       help="Sondovací email")
    probe.add_argument("--probe-adresa", default=DEFAULT_PROBE_CREDENTIALS["adresa"],
                       help="Sondovacia adresa")
    return parser


def main():
    parser = build_arg_parser()
    args = parser.parse_args()

    if args.debug:
        logging.getLogger("mzv").setLevel(logging.DEBUG)

    # Aktualizovať technické parametre podľa CLI
    CONFIG["cf_wait_timeout"] = args.cf_timeout
    CONFIG["max_months"] = args.max_months

    # Zostaviť sondovacie credentials z CLI argumentov
    probe_credentials = {
        "meno": args.probe_meno,
        "priezvisko": args.probe_priezvisko,
        "telefon": args.probe_telefon,
        "email": args.probe_email,
        "adresa": args.probe_adresa,
    }

    user_config = load_user_config(config_file=args.config)

    log.info("=" * 60)
    log.info("🚀 MZV.sk Reservation Monitor")
    log.info(f"   Používateľ: {user_config['meno']} {user_config['priezvisko']}")
    log.info(f"   ntfy: {user_config['ntfy_topic']}")
    log.info(f"   Sonda: {probe_credentials['meno']} {probe_credentials['priezvisko']}")
    log.info(f"   Max termínov v notifikácii: {args.max_slots}")
    log.info(f"   Rezervácia: {'ÁNO' if args.reserve else 'NIE (iba notifikácia)'}")
    log.info("=" * 60)

    driver = None
    try:
        driver = create_browser(headless=args.headless)
        log.info("✅ Prehliadač spustený.")

        check_count = 0
        while True:
            check_count += 1
            log.info(f"\n{'='*60}")
            log.info(f"🔍 Kontrola #{check_count} — {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}")
            log.info(f"{'='*60}")

            try:
                slots = run_check(
                    driver, user_config,
                    reserve=args.reserve,
                    max_slots=args.max_slots,
                    probe_credentials=probe_credentials,
                    max_months=args.max_months,
                )
            except WebDriverException as e:
                log.error(f"❌ Browser chyba: {e}")
                log.info("Reštartujem prehliadač...")
                try:
                    driver.quit()
                except Exception:
                    pass
                time.sleep(5)
                driver = create_browser(headless=args.headless)
                continue

            if slots is None:
                log.warning("⚠️ Kontrola zlyhala.")
            elif not slots:
                log.info("😔 Žiadne voľné termíny.")

            if not args.loop:
                break

            log.info(f"⏳ Ďalšia kontrola o {args.interval}s...")
            time.sleep(args.interval)

    except KeyboardInterrupt:
        log.info("\n👋 Ukončené (Ctrl+C).")
    except Exception as e:
        log.error(f"❌ Fatálna chyba: {e}")
        import traceback
        traceback.print_exc()
        if driver:
            save_debug(driver, "FATAL")
    finally:
        if driver:
            try:
                driver.quit()
            except Exception:
                pass
        log.info("Hotovo.")


if __name__ == "__main__":
    main()
