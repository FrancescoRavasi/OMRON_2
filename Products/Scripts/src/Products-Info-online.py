import os
import json
import string
import itertools
import time
import asyncio
import random
from datetime import datetime
from dotenv import load_dotenv
from playwright.async_api import async_playwright

load_dotenv()

# Backoff esponenziale con cap e jitter per gestire rate-limit in modo efficiente.
# Formula: min(base * 2^attempt, max_wait) + jitter casuale tra 0 e 2s.
# Es: tentativo 0 → ~10s, 1 → ~20s, 2 → ~40s, 3+ → ~120s (cap).
async def exponential_backoff(attempt, base=10, max_wait=120):
    wait = min(base * (2 ** attempt), max_wait) + random.uniform(0, 2)
    print(f"\n[⚠️ AVVISO] Rate limit / sospensione rilevata. Backoff esponenziale: attesa {wait:.1f}s (tentativo {attempt + 1})...")
    await asyncio.sleep(wait)

def print_progress_bar(iteration, total, prefix='', suffix='', length=30, fill='█'):
    percent = ("{0:.1f}").format(100 * (iteration / float(total)))
    filled_length = int(length * iteration // total)
    bar = fill * filled_length + '-' * (length - filled_length)
    print(f'\r{prefix} |{bar}| {percent}% {iteration}/{total} {suffix}', end='\r')
    if iteration == total:
        print()

def flatten_product_fields(value, prefix):
    """Keep nested product fields addressable and lists as JSON text."""
    result = {}
    if not isinstance(value, dict):
        return result
    for key, item in value.items():
        name = f"{prefix}.{key}"
        if isinstance(item, dict):
            result.update(flatten_product_fields(item, name))
        elif isinstance(item, list):
            result[name] = json.dumps(item, ensure_ascii=False)
        else:
            result[name] = item if item is not None else ""
    return result

async def main():
    BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
    DATA_DIR = os.path.join(BASE_DIR, 'data', 'products')
    
    os.makedirs(DATA_DIR, exist_ok=True)
    
    # Modalità online: default su tutte le combinazioni o query singola da ENV
    with open(os.path.join(BASE_DIR, 'settings.json'), encoding='utf-8') as settings_file:
        settings = json.load(settings_file)
    single_query = os.getenv('SINGLE_QUERY', settings.get('single_query', '')).strip()
    if single_query:
        combinations = [single_query.strip()]
        print(f"Modalità online: Ricerca singola per '{single_query}'")
    else:
        chars = string.ascii_lowercase + string.digits
        combinations = [''.join(p) for p in itertools.product(chars, repeat=2)]
        combinations.reverse()
        print("Modalità online: Scansione completa di tutte le combinazioni di 2 caratteri (1296 combinazioni).")
        
    total_combinations = len(combinations)
    
    seen_ids = set()
    all_products = []
    completed_combos = set()
    
    LISTA_FILE = None
    RIEPILOGO_FILE = None
    
    # Cerca un file di riepilogo esistente per riprendere la sessione
    existing_summaries = [f for f in os.listdir(DATA_DIR) if f.startswith('riepilogo_') and f.endswith('.txt')]
    if len(combinations) == 1:
        c = combinations[0]
        existing_summaries = [f for f in existing_summaries if f.startswith(f'riepilogo_{c}_')]
    existing_summaries.sort()
    
    if existing_summaries:
        latest_summary = existing_summaries[-1]
        RIEPILOGO_FILE = os.path.join(DATA_DIR, latest_summary)
        if len(combinations) == 1:
            prefix = f'riepilogo_{combinations[0]}_'
            timestamp_part = latest_summary[len(prefix):].replace('.txt', '')
            LISTA_FILE = os.path.join(DATA_DIR, f'lista_{combinations[0]}_{timestamp_part}.json')
        else:
            timestamp_part = latest_summary.replace('riepilogo_', '').replace('.txt', '')
            LISTA_FILE = os.path.join(DATA_DIR, f'lista_{timestamp_part}.json')
        
        print(f"Trovato file di riepilogo esistente: {RIEPILOGO_FILE}. Ripresa della sessione in corso...")
        
        if os.path.exists(RIEPILOGO_FILE):
            with open(RIEPILOGO_FILE, 'r', encoding='utf-8') as rf:
                for line in rf:
                    parts = line.split(':')
                    if parts:
                        combo_key = parts[0].strip()
                        completed_combos.add(combo_key)
                            
        if os.path.exists(LISTA_FILE):
            try:
                with open(LISTA_FILE, 'r', encoding='utf-8') as f:
                    data_json = json.load(f)
                    all_products = data_json.get('data', [])
                    for item in all_products:
                        uid = item.get('oc_code') or item.get('OC Code') or item.get('Codice')
                        if uid:
                            seen_ids.add(uid)
                print(f"Caricati {len(all_products)} prodotti unici esistenti da {LISTA_FILE}.")
            except Exception as e:
                print(f"Impossibile leggere {LISTA_FILE}: {e}")
                
    if not RIEPILOGO_FILE:
        start_time_str = datetime.now().strftime("%Y%m%d_%H%M")
        if len(combinations) == 1:
            c = combinations[0]
            LISTA_FILE = os.path.join(DATA_DIR, f'lista_{c}_{start_time_str}.json')
            RIEPILOGO_FILE = os.path.join(DATA_DIR, f'riepilogo_{c}_{start_time_str}.txt')
        else:
            LISTA_FILE = os.path.join(DATA_DIR, f'lista_{start_time_str}.json')
            RIEPILOGO_FILE = os.path.join(DATA_DIR, f'riepilogo_{start_time_str}.txt')
        print(f"Avvio nuova ricerca. File di output: {LISTA_FILE} e {RIEPILOGO_FILE}")
        
    print(f"Totale elementi/combinazioni da scansionare: {total_combinations} (Già completate: {len(completed_combos)})")
    
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        
        context = await browser.new_context()
        page = await context.new_page()

        try:
            username = os.getenv('OMRON_USERNAME')
            password = os.getenv('OMRON_PASSWORD')
            if username and password:
                print("Eseguendo il login automatico con le credenziali d'ambiente (.env)...")
                await page.goto('https://industrial.omron.it/it/login')
                # 'domcontentloaded' è più robusto di 'networkidle' su pagine con polling/websocket attivi
                await page.wait_for_load_state('domcontentloaded')
                
                try:
                    cookie_selectors = [
                        '#onetrust-accept-btn-handler',
                        'button:has-text("Accetta tutti")',
                        'button:has-text("Accetta")',
                        'button:has-text("Accept all")',
                        'button:has-text("Accept")',
                        '#accept-cookies',
                        '.cookie-accept',
                        'text=Accetta',
                        'text=Accetta tutti'
                    ]
                    for sel in cookie_selectors:
                        btn = page.locator(sel).first
                        if await btn.is_visible(timeout=1000):
                            await btn.click(force=True)
                            await page.wait_for_timeout(1000)
                            break
                except Exception:
                    pass

                print("Inserimento email...")
                email_input = page.locator('input[name="emailAddress"]').locator('visible=true').first
                await email_input.wait_for(state="visible", timeout=10000)
                await email_input.fill(username)

                print("Inserimento password...")
                password_input = page.locator('input[name="password"]').locator('visible=true').first
                await password_input.wait_for(state="visible", timeout=10000)
                await password_input.fill(password)
                
                print("Invio form di login (click sul pulsante submit)...")
                submit_btn = page.locator('button[type="submit"], button[name="submit_button"], button.blue').locator('visible=true').first
                await submit_btn.wait_for(state="visible", timeout=10000)
                
                try:
                    async with page.expect_navigation(timeout=60000, wait_until='domcontentloaded'):
                        await submit_btn.click(force=True)
                except Exception as nav_err:
                    print(f"Avviso durante attesa navigazione standard: {nav_err}. Procedo comunque...")
                
                print("Login completato, navigazione alla dashboard...")
                await page.goto('https://industrial.omron.it/it/dashboard/product-information')
                # 'domcontentloaded' è più robusto di 'networkidle' su pagine con polling/websocket attivi
                await page.wait_for_load_state('domcontentloaded')
            else:
                raise Exception("Credenziali OMRON_USERNAME/OMRON_PASSWORD non fornite nel file .env.")
            
            sem = asyncio.Semaphore(4)

            async def fetch_product_detail(item_candidate):
                raw_detail = {}
                oc_code = item_candidate['oc_code']
                list_price = item_candidate['list_price']
                item_name = item_candidate['item_name_fallback']
                catalog_description = ''
                european_quantity = ''
                stocked_item_indicator = ''
                desc = item_candidate['desc_fallback']
                discount_family_code = ''
                discount_family = ''
                classification = ''
                lead_time_in_weeks = ''
                metel_code = ''

                detail_url = f'https://industrial.omron.it/it/api/product_information/products/{oc_code}'
                async with sem:
                    try:
                        detail_resp = await page.request.get(detail_url, timeout=5000)
                        if detail_resp.status == 200:
                            detail_json = await detail_resp.json()
                            prod_info = detail_json.get('data') if isinstance(detail_json, dict) and 'data' in detail_json else detail_json
                            if isinstance(prod_info, dict):
                                raw_detail = prod_info
                                item_name = prod_info.get('item_name') or item_name
                                catalog_description = prod_info.get('catalog_description') or ''
                                eq = prod_info.get('european_quantity')
                                european_quantity = eq if eq is not None else ''
                                sii = prod_info.get('stocked_item_indicator')
                                stocked_item_indicator = sii if sii is not None else ''
                                desc = prod_info.get('description') or desc
                                discount_family_code = prod_info.get('discount_family_code') or ''
                                discount_family = prod_info.get('discount_family') or ''
                                classification = prod_info.get('classification') or ''
                                lt = prod_info.get('lead_time_in_weeks')
                                lead_time_in_weeks = lt if lt is not None else ''
                                metel_code = prod_info.get('metel_code') or ''
                        elif detail_resp.status in (429, 503):
                            await exponential_backoff(0)
                    except Exception:
                        pass

                return {
                    **flatten_product_fields(item_candidate["raw_search"], "search"),
                    **flatten_product_fields(raw_detail, "detail"),
                    "colonna_a": "",
                    "item_name": item_name,
                    "catalog_description": catalog_description,
                    "oc_code": oc_code,
                    "european_quantity": european_quantity,
                    "stocked_item_indicator": stocked_item_indicator,
                    "colonna_g": "",
                    "colonna_h": "",
                    "description_i": desc,
                    "description_j": desc,
                    "colonna_k": "",
                    "discount_family_code": discount_family_code,
                    "discount_family": discount_family,
                    "list_price": list_price,
                    "colonna_o": "",
                    "classification": classification,
                    "colonna_q": "",
                    "lead_time_in_weeks": lead_time_in_weeks,
                    "metel_code": metel_code
                }

            for index, combo in enumerate(combinations, start=1):
                if combo in completed_combos:
                    print_progress_bar(index, total_combinations, prefix='Avanzamento', suffix=f"Saltato ({combo})")
                    continue
                
                print_progress_bar(index, total_combinations, prefix='Avanzamento', suffix=f"Elaborazione '{combo}'")
                
                # 1° ENDPOINT PRIMARIO: Ricerca elenco prodotti tramite query name (combo)
                url = f'https://industrial.omron.it/it/api/product_information/products?name={combo}'
                
                success = False
                response = None
                
                for attempt in range(1, 6):
                    try:
                        response = await page.request.get(url)
                        if response.status == 200:
                            success = True
                            break
                        elif response.status in (429, 503, 403):
                            print(f"\n[Tentativo {attempt}/5] Rilevato status server {response.status} per '{combo}'.")
                            await exponential_backoff(attempt - 1)
                        else:
                            print(f"\nTentativo {attempt}/5: API Error {response.status} per '{combo}'.")
                            await exponential_backoff(attempt - 1, base=3, max_wait=30)
                    except Exception as req_err:
                        print(f"\nTentativo {attempt}/5: Errore di rete ({req_err}) per '{combo}'.")
                        await exponential_backoff(attempt - 1, base=3, max_wait=30)
                
                if not success:
                    print(f"\nErrore persistente per '{combo}'. Backoff esponenziale finale...")
                    await exponential_backoff(4)  # Massimo cap (~120s) per errore persistente dopo 5 tentativi
                    with open(RIEPILOGO_FILE, 'a', encoding='utf-8') as rf:
                        rf.write(f"{combo}: ERRORE CONNESSIONE / RATE LIMIT (SALTATO)\n")
                    continue
                
                if response and response.status == 200:
                    product_data = await response.json()
                    product_list = product_data.get('data', []) if isinstance(product_data, dict) else []
                    found_count = len(product_list)

                    candidates = []
                    for item in product_list:
                        status_text = str(item.get('status_text') or item.get('statusText') or item.get('status') or '').strip()
                        if not settings.get('include_discontinued', False) and 'discontinued' in status_text.lower():
                            continue

                        oc_code = item.get('oc_code') or item.get('name')
                        if not oc_code or oc_code in seen_ids:
                            continue

                        seen_ids.add(oc_code)

                        candidates.append({
                            'raw_search': item,
                            'oc_code': oc_code,
                            'list_price': item.get('list_price') or item.get('net_price_eur') or 'Non disponibile',
                            'item_name_fallback': item.get('item_name') or oc_code,
                            'desc_fallback': item.get('description') or ''
                        })

                    new_count = len(candidates)
                    if candidates:
                        # Esecuzione concorrente controllata (max 4 connessioni simultanee)
                        batch_products = await asyncio.gather(*[fetch_product_detail(c) for c in candidates])
                        all_products.extend(batch_products)

                    with open(RIEPILOGO_FILE, 'a', encoding='utf-8') as rf:
                        rf.write(f"{combo}: {found_count} risultati (nuovi validi: {new_count})\n")

                    completed_combos.add(combo)

                    # Salvataggio compatto (senza indent=4) ogni 10 combo con nuovi prodotti per minimizzare l'I/O disco
                    if new_count > 0 and len(completed_combos) % 10 == 0:
                        with open(LISTA_FILE, 'w', encoding='utf-8') as f:
                            json.dump({"data": all_products}, f, ensure_ascii=False)
                    elif new_count > 0 and not os.path.exists(LISTA_FILE):
                        with open(LISTA_FILE, 'w', encoding='utf-8') as f:
                            json.dump({"data": all_products}, f, ensure_ascii=False)
                
                # Jitter leggero (50–100ms) SOLO se la ricerca ha prodotto risultati; saltato se 0 risultati
                if found_count > 0:
                    await asyncio.sleep(random.uniform(0.05, 0.1))
            
            # Assicura il salvataggio finale del JSON prima della conversione Excel (compatto e veloce)
            if all_products and LISTA_FILE:
                with open(LISTA_FILE, 'w', encoding='utf-8') as f:
                    json.dump({"data": all_products}, f, ensure_ascii=False)

            print(f"\n\nProcesso completato! Totale prodotti unici salvati in {LISTA_FILE}: {len(all_products)}")

            discovered = sorted({key for product in all_products for key in product
                                 if key.startswith(("search.", "detail."))})
            if discovered:
                with open(os.path.join(DATA_DIR, "field_catalog.json"), "w", encoding="utf-8") as catalog_file:
                    json.dump(discovered, catalog_file, ensure_ascii=False, indent=2)

            # Conversione automatica in Excel con streaming (write_only=True) per 33k+ righe veloci e a basso consumo RAM
            if all_products:
                try:
                    import openpyxl
                    wb = openpyxl.Workbook(write_only=True)
                    ws = wb.create_sheet(title="Availability")
                    wb.create_sheet(title="Orders in Status 400")
                    
                    # Definizione esatta delle colonne da A a S
                    columns_map = [(c["key"], c["label"]) for c in settings["columns"] if c.get("enabled", True)]
                    if not columns_map:
                        raise ValueError("Selezionare almeno una colonna")
                    
                    # Intestazioni colonne (A..S)
                    headers = [header_label for _, header_label in columns_map]
                    ws.append(headers)
                    
                    # Righe dati ordinate in streaming
                    for prod in all_products:
                        row = [prod.get(key, '') for key, _ in columns_map]
                        for index, (key, _) in enumerate(columns_map):
                            value = str(row[index]).strip()
                            if key == "stocked_item_indicator":
                                row[index] = {"3": "P", "1": "Q"}.get(value, row[index])
                            elif key == "lead_time_in_weeks" and value.lower().endswith(" settimane"):
                                row[index] = value[:-len(" settimane")].strip()
                        ws.append(row)
                        
                    timestamp_now = datetime.now().strftime("%Y%m%d%H%M%S")
                    excel_filename = os.path.join(DATA_DIR, f'Disponibilità AM.xlsx')
                    
                    print(f"Generazione del file Excel in corso: {excel_filename}")
                    wb.save(excel_filename)
                    print(f"Conversione Excel completata con successo: {excel_filename}")
                    
                    # Elimina i file intermedi solo se NON siamo in CI.
                    # In CI (KEEP_INTERMEDIATE_FILES=true) la pulizia è delegata al workflow
                    # dopo che gli artifact sono stati caricati.
                    if os.getenv('KEEP_INTERMEDIATE_FILES', '').lower() != 'true':
                        if LISTA_FILE and os.path.exists(LISTA_FILE):
                            os.remove(LISTA_FILE)
                            print(f"File JSON temporaneo eliminato: {LISTA_FILE}")
                        if RIEPILOGO_FILE and os.path.exists(RIEPILOGO_FILE):
                            os.remove(RIEPILOGO_FILE)
                            print(f"File di riepilogo TXT eliminato: {RIEPILOGO_FILE}")
                    else:
                        print(f"KEEP_INTERMEDIATE_FILES=true: file JSON e TXT mantenuti per l'upload degli artifact.")
                except Exception as excel_err:
                    print(f"Avviso: impossibile generare il file Excel: {excel_err}")

        except Exception as e:
            print(f'\nError: {e}')
            raise e
        finally:
            await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
