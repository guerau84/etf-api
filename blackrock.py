
import requests
import pandas as pd
import io
import csv
import re
from urllib.parse import urljoin

# =====================================================
# CONFIGURACION
# =====================================================

URL_CATALOGO = (
    "https://www.ishares.com/us/product-screener/"
    "product-screener-v3.1.jsn"
    "?dcrPath=/templatedata/config/product-screener-v3/data/"
    "en/us-ishares/ishares-product-screener-backend-config"
    "&siteEntryPassthrough=true"
)

URL_BASE = "https://www.ishares.com"

AJAX_ID = "1467271812596"

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "text/csv,application/json,*/*"
}


# =====================================================
# 1. DESCARGAR CATALOGO
# =====================================================

def descargar_catalogo():

    r = requests.get(
        URL_CATALOGO,
        headers=HEADERS,
        timeout=30
    )

    r.raise_for_status()

    return r.json()


# =====================================================
# 2. BUSCAR ETF Y OBTENER PRODUCT ID
# =====================================================

def buscar_producto(ticker, catalogo):

    ticker = ticker.upper().strip()

    def recorrer(obj):

        if isinstance(obj, dict):

            if str(
                obj.get("localExchangeTicker", "")
            ).upper() == ticker:
                yield obj

            for value in obj.values():
                yield from recorrer(value)

        elif isinstance(obj, list):

            for item in obj:
                yield from recorrer(item)

    productos = list(recorrer(catalogo))

    if not productos:
        raise ValueError(f"No se encuentra el ETF {ticker}")

    if len(productos) > 1:
        print("Aviso: hay varios resultados para este ticker.")

    producto = productos[0]

    # Recuperamos la URL de la ficha
    product_page = producto.get("productPageUrl", "")

    # Intentamos obtener el ID del campo portfolioId
    product_id = producto.get("portfolioId")

    # Si no existe, lo extraemos de la URL
    if not product_id and product_page:

        match = re.search(
            r"/products/(\d+)",
            product_page
        )

        if match:
            product_id = match.group(1)

    if not product_id:
        raise ValueError("No se ha podido obtener el product_id")

    return {
        "ticker": ticker,
        "product_id": str(product_id),
        "isin": producto.get("isin"),
        "nombre": producto.get("fundName"),
        "product_page": urljoin(URL_BASE, product_page)
    }


# =====================================================
# 3. CONSTRUIR URL HOLDINGS
# =====================================================

def generar_url_holdings(etf):

    return (
        f"{URL_BASE}/us/products/"
        f"{etf['product_id']}/"
        f"{AJAX_ID}.ajax"
        f"?fileType=csv"
        f"&fileName={etf['ticker']}_holdings"
        f"&dataType=fund"
    )


# =====================================================
# 4. DESCARGAR Y PROCESAR HOLDINGS
# =====================================================

def descargar_holdings(etf):

    url = generar_url_holdings(etf)

    r = requests.get(
        url,
        headers=HEADERS,
        timeout=30
    )

    r.raise_for_status()

    contenido = r.text

    # Comprobar si recibimos HTML en vez de CSV
    if "<html" in contenido[:2000].lower():
        raise ValueError(
            "BlackRock ha devuelto HTML en lugar del CSV. "
            "El endpoint AJAX puede haber cambiado."
        )

    # Localizar automáticamente la fila de encabezados
    lineas = contenido.splitlines()

    inicio = None

    for i, linea in enumerate(lineas):

        columnas = next(csv.reader([linea]))

        columnas = [
            c.strip().lower()
            for c in columnas
        ]

        if "ticker" in columnas and (
            "weight (%)" in columnas
            or "name" in columnas
        ):
            inicio = i
            break

    if inicio is None:
        raise ValueError(
            "No se ha encontrado la tabla de holdings"
        )

    # Leer CSV desde la fila de encabezados
    df = pd.read_csv(
        io.StringIO("\n".join(lineas[inicio:])),
        on_bad_lines="skip"
    )

    df.columns = df.columns.str.strip()

    # Eliminar filas vacías
    if "Ticker" in df.columns:
        df = df.dropna(subset=["Ticker"])

    # Convertir peso a número
    if "Weight (%)" in df.columns:
        df["Weight (%)"] = pd.to_numeric(
            df["Weight (%)"],
            errors="coerce"
        )

        df = df.sort_values(
            "Weight (%)",
            ascending=False
        )

    return df


# =====================================================
# 5. MOSTRAR COMPOSICION DEL ETF
# =====================================================

def mostrar_composicion(ticker, catalogo):

    # Buscar ETF
    etf = buscar_producto(ticker, catalogo)

    print("\n" + "=" * 65)
    print("INFORMACION DEL ETF")
    print("=" * 65)

    print("Nombre:", etf["nombre"])
    print("Ticker:", etf["ticker"])
    print("ISIN:", etf["isin"])
    print("Product ID:", etf["product_id"])
    print("Ficha:", etf["product_page"])

    # Descargar posiciones
    df = descargar_holdings(etf)

    print("\n" + "=" * 65)
    print("COMPOSICION DEL ETF")
    print("=" * 65)

    # Columnas que queremos mostrar
    columnas = [
        "Ticker",
        "Name",
        "Asset Class",
        "Weight (%)",
        "Sector",
        "Location"
    ]

    disponibles = [
        c for c in columnas
        if c in df.columns
    ]

    resultado = df[disponibles].copy()

    print(resultado.to_string(index=False))

    print("\nNumero de posiciones:", len(df))

    # Guardar CSV
    nombre_archivo = f"{ticker}_holdings.csv"

    df.to_csv(
        nombre_archivo,
        index=False,
        encoding="utf-8-sig"
    )

    print("\nArchivo guardado:", nombre_archivo)

    return df


# =====================================================
# 6. EJECUCION
# =====================================================

if __name__ == "__main__":

    # Descargar catalogo una sola vez
    catalogo = descargar_catalogo()

    # ETF que queremos consultar
    ticker = "IVV"

    df = mostrar_composicion(
        ticker,
        catalogo
    )
