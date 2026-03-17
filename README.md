# MZV.sk Reservation Slot Monitor

Automaticky monitoruje voľné konzulárne termíny na MZV.sk (Praha - ČR)
pre službu "Vydávanie občianskeho preukazu v zahraničí".

## Ako to funguje

1. Skript otvorí Chrome a prejde 3-krokový flow na MZV.sk:
   - Vstupná stránka → klik "Rezervácia stretnutia"
   - Formulár → vyplní sondovacie (falošné) kontaktné údaje → odošle
   - Kalendár → cez AJAX skontroluje N mesiacov dopredu
2. Ak nájde deň s voľnými miestami → pošle push notifikáciu (ntfy.sh)
3. Ak spustíš s `--reserve`, automaticky zarezeruje najskorší termín
4. V loop režime opakuje kontrolu každých 5 minút

## ⚠️ Cloudflare Turnstile

MZV.sk používa Cloudflare ochranu. Pri prvom spustení (a občas aj neskôr)
sa zobrazí "Verify you are human" challenge. **Musíš ho vyriešiť manuálne**
kliknutím v okne prehliadača. Skript:
- Detekuje Cloudflare challenge automaticky
- Pošle ti ntfy notifikáciu že treba kliknúť
- Čaká max 5 minút na tvoje kliknutie
- Používa perzistentný Chrome profil → Cloudflare si ťa zapamätá

**Preto treba bežať na desktope, nie v headless Dockeri.**

## Inštalácia

```bash
# Python 3.14+
python3.14 -m venv venv
source venv/bin/activate

# Runtime závislosti
pip install -r requirements.txt

# Chrome musí byť nainštalovaný (nie Chromium)
# Na Ubuntu/Debian:
# wget -q -O - https://dl.google.com/linux/linux_signing_key.pub | sudo apt-key add -
# echo "deb http://dl.google.com/linux/chrome/deb/ stable main" | sudo tee /etc/apt/sources.list.d/google-chrome.list
# sudo apt update && sudo apt install google-chrome-stable
```

## Konfigurácia

Skopíruj príklad a vyplň svoje údaje:

```bash
cp config.json.example config.json
# Uprav config.json — povinne zmeň ntfy_topic!
```

```json
{
  "ntfy_topic": "moj-unikatny-topic-zmenme",
  "meno": "Milan",
  "priezvisko": "Trnavský",
  "telefon": "+420700000000",
  "email": "milan.trnavsky@gmail.com",
  "adresa": "Testovacia 1, Praha 1"
}
```

> **Poznámka:** `config.json` je v `.gitignore` — tvoje údaje sa nikdy neodošlú na GitHub.

## ntfy.sh notifikácie

1. Nainštaluj [ntfy app](https://ntfy.sh/) na telefón (Android/iOS)
2. Prihlás sa na topic rovnaký ako v `ntfy_topic`
3. Hotovo — dostaneš push keď sa nájde termín

## Spustenie

```bash
# Jednorazová kontrola (len notifikácia, bez rezervácie)
python mzv_monitor.py

# Jednorazová kontrola + automatická rezervácia ak sa nájde termín
python mzv_monitor.py --reserve

# Loop režim (kontrola každých 5 minút)
python mzv_monitor.py --loop

# Vlastný interval (180 sekúnd) + rezervácia
python mzv_monitor.py --loop --interval 180 --reserve

# Zobraziť max 5 termínov v notifikácii (default: 3)
python mzv_monitor.py --max-slots 5

# Kontrolovať 3 mesiace dopredu (default: 6)
python mzv_monitor.py --max-months 3

# Vlastné sondovacie údaje (falošné, pre prvotný check)
python mzv_monitor.py --probe-meno Test --probe-priezvisko Monitor \
    --probe-telefon +420700000000 --probe-email test@example.com \
    --probe-adresa "Testovacia 1, Praha 1"

# Vlastný config súbor
python mzv_monitor.py --config /cesta/k/mojconfig.json

# Debug screenshoty
python mzv_monitor.py --debug
```

## Parametre

| Parameter | Default | Popis |
|-----------|---------|-------|
| `--loop` | nie | Opakuj v slučke |
| `--interval SEC` | `300` | Interval medzi kontrolami (s) |
| `--reserve` | nie | Rezervuj termín ak sa nájde |
| `--max-slots N` | `3` | Max termínov v ntfy notifikácii |
| `--max-months N` | `6` | Mesiacov dopredu na kontrolu |
| `--cf-timeout SEC` | `300` | Max čakanie na Cloudflare riešenie (s) |
| `--config PATH` | `config.json` | Cesta ku config súboru |
| `--headless` | nie | Headless Chrome (⚠️ Cloudflare blokuje) |
| `--debug` | nie | Debug logging + screenshoty |
| `--probe-meno` | `Milan` | Sondovacie meno |
| `--probe-priezvisko` | `Trnavský` | Sondovacie priezvisko |
| `--probe-telefon` | `+420700000000` | Sondovací telefón |
| `--probe-email` | `milan.trnavsky@gmail.com` | Sondovací email |
| `--probe-adresa` | `Testovacia 1, Praha 1` | Sondovacia adresa |

## Testy

```bash
# Inštalácia dev závislostí
pip install -r requirements-dev.txt

# Spustenie testov (nevyžaduje Chrome ani internet)
pytest test_mzv_monitor.py -v
```

Testy pokrývajú:
- Zoradenie termínov (`slot_sort_key`)
- Parsovanie AJAX odpovede (`parse_calendar_data`)
- Zostavenie ntfy správy s limitom (`build_notification_message`)
- Detekciu Cloudflare challenge (`is_cloudflare_challenge`)
- Načítanie config.json (`load_user_config`)
- CLI argumenty a predvolené hodnoty (`build_arg_parser`)
- Celý check cyklus bez reálneho browsera (`run_check`)

## Štruktúra projektu

```
mzv_monitor/
├── mzv_monitor.py          # Hlavný skript
├── test_mzv_monitor.py     # Unit testy
├── requirements.txt        # Runtime závislosti
├── requirements-dev.txt    # Dev/test závislosti
├── config.json.example     # Príklad konfigurácie
├── config.json             # Tvoje údaje (gitignore!)
├── README.md
├── debug/                  # Debug screenshoty (auto-vytvorený)
└── ~/.mzv_monitor_chrome_profile/  # Perzistentný Chrome profil
```

## Technické detaily

### 3-krokový flow
1. `https://www.mzv.sk/sk/web/sk/submission-application?eGovCode=OP`
   → klik `button.mzv-sa-btn-reservation`
2. Formulár (Liferay portlet) → namespace `_sk_mzv_portal_eform_portlet_..._`
   → polia: zuType, name, surname, phoneType, phone, email, address
   → submit cez `button.mzv-sa-submit-button`
3. Kalendár → AJAX endpoint `getDaysOfMonth` vracia JSON:
   `{"year": 2026, "month": 2, "calendar": {"1": 0, "15": 3, ...}}`

### AJAX endpoint
```
/sk/reservation?p_p_id=...ReservationPortlet_INSTANCE_FjQ2z6wwqKjC
  &p_p_lifecycle=2&p_p_resource_id=%2FgetDaysOfMonth
  &..._year=2026&..._month=2
```
Odpoveď: `calendar[day] > 0` = voľné miesta v daný deň.
