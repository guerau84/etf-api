
import requests
import json
from pathlib import Path
from datetime import datetime

# ==========================================
# CONFIGURACION
# ==========================================

URL = "https://www.amundietf.es/mapi/ProductAPI/getProductsData"

# ISIN que queremos consultar
ISINS = [
    "LU1681043599",
    # "LU1681043672",
    # "LU1681043839",
]

CARPETA_RESULTADOS = Path("resultados")
CARPETA_RESULTADOS.mkdir(exist_ok=True)

# ==========================================
# CABECERAS HTTP (COPIADAS DE CHROME)
# ==========================================

HEADERS = {
    "sec-ch-ua-platform": '"Windows"',
    "Referer": "https://www.amundietf.es/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/158.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "sec-ch-ua": (
        '"Chromium";v="158", '
        '"Not.A/Brand";v="24", '
        '"Google Chrome";v="158"'
    ),
    "Content-Type": "application/json",
    "sec-ch-ua-mobile": "?0"
}

# ==========================================
# CARGAR PAYLOAD ORIGINAL
# ==========================================

with open("payload.json", "r", encoding="utf-8") as f:
    payload = json.load(f)

# Sustituimos los ISIN originales por los solicitados
payload["productIds"] = ISINS

# ==========================================
# REALIZAR PETICION
# ==========================================

print("Consultando Amundi...")
print("ISIN:", ISINS)

try:
    response = requests.post(
        URL,
        headers=HEADERS,
        json=payload,
        timeout=120
    )

    print("\nCódigo HTTP:", response.status_code)

    response.raise_for_status()

    # Convertir respuesta a JSON
    data = response.json()

    # ======================================
    # GUARDAR RESPUESTA ORIGINAL
    # ======================================

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    archivo = CARPETA_RESULTADOS / f"amundi_{timestamp}.json"

    with open(archivo, "w", encoding="utf-8") as f:
        json.dump(
            data,
            f,
            ensure_ascii=False,
            indent=2
        )

    print("\nConsulta completada correctamente.")
    print("Archivo guardado:", archivo)

    # ======================================
    # INFORMACION DE LA RESPUESTA
    # ======================================

    print("\nEstructura de la respuesta:")

    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, list):
                print(f"- {key}: lista ({len(value)} elementos)")
            elif isinstance(value, dict):
                print(f"- {key}: objeto")
            else:
                print(f"- {key}: {value}")

    elif isinstance(data, list):
        print("Lista de", len(data), "elementos")

    print("\nPrimeros 3000 caracteres:")
    print(json.dumps(data, ensure_ascii=False, indent=2)[:3000])

except requests.exceptions.HTTPError as e:
    print("\nError HTTP:", e)
    print(response.text[:5000])

except requests.exceptions.RequestException as e:
    print("\nError de conexión:", e)

except ValueError:
    print("\nLa respuesta no es un JSON válido:")
    print(response.text[:5000])
