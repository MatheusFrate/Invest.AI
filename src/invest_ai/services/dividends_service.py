"""
Módulo para consultar dividendos/JCP históricos de ativos da B3 via Yahoo Finance
e B3 (eventos corporativos), calcular proventos brutos/líquidos com IRRF de 15%
para JCP e cruzar com a linha do tempo das movimentações.
"""

import base64
import concurrent.futures
import json
import threading
import urllib.request
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from invest_ai.core.engine import Transaction


ALIQUOTA_IRRF_JCP = 0.15
_B3_CACHE_LOCK = threading.Lock()
_B3_CORPORATE_CACHE: Dict[str, Dict] = {}


def parse_date(date_str: str) -> Optional[datetime]:
    if not date_str:
        return None
    try:
        limpa = str(date_str).strip().split()[0].split("T")[0]
        if "/" in limpa:
            parts = limpa.split("/")
            if len(parts) == 3:
                return datetime(int(parts[2]), int(parts[1]), int(parts[0]))
        elif "-" in limpa:
            parts = limpa.split("-")
            if len(parts) == 3:
                return datetime(int(parts[0]), int(parts[1]), int(parts[2]))
    except Exception:
        pass
    return None


def _parse_b3_payment_date(date_str: object) -> Optional[datetime]:
    """Converte data de pagamento da B3 descartando datas sentinelas inválidas."""
    dt = parse_date(str(date_str or ""))
    if dt and 1990 <= dt.year <= 2100:
        return dt
    return None


def _formatar_data_evento(val: object) -> Tuple[str, Optional[datetime]]:
    """Normaliza uma data de evento de provento para string DD/MM/YYYY e datetime."""
    if isinstance(val, datetime):
        return val.strftime("%d/%m/%Y"), val
    dt = parse_date(str(val or ""))
    if dt:
        return dt.strftime("%d/%m/%Y"), dt
    texto = str(val or "").strip()
    return texto, None


def _parse_br_float(val: object) -> float:
    """Converte número em string brasileira (ex: '0,018182') ou float para float."""
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    texto = str(val).strip()
    if not texto:
        return 0.0
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".")
    elif "," in texto:
        texto = texto.replace(",", ".")
    try:
        return float(texto)
    except ValueError:
        return 0.0


def _formatar_cnpj(cnpj_raw: object) -> str:
    """Formata CNPJ com 14 dígitos para XX.XXX.XXX/XXXX-XX; caso contrário retorna o texto original."""
    texto = str(cnpj_raw or "").strip()
    digitos = "".join(ch for ch in texto if ch.isdigit())
    if len(digitos) == 14:
        return f"{digitos[:2]}.{digitos[2:5]}.{digitos[5:8]}/{digitos[8:12]}-{digitos[12:]}"
    return texto


def _inferir_tipo_provento_padrao(ticker: str) -> str:
    """Retorna 'rendimento' para tickers terminados em 11 (FIIs/ETFs) ou 'dividendo' para os demais."""
    clean = (ticker or "").strip().upper()
    if clean.endswith("11"):
        return "rendimento"
    return "dividendo"


def _normalizar_rotulo_provento(raw_label: Optional[str], ticker: str = "") -> str:
    """Normaliza rótulos de eventos corporativos (B3/Brapi/mocks) para 'dividendo', 'jcp' ou 'rendimento'."""
    label = str(raw_label or "").strip().lower()
    if label:
        if "jcp" in label or "jrs cap" in label or "juros" in label:
            return "jcp"
        if "rendimento" in label or "rend" in label:
            return "rendimento"
        if "dividendo" in label or "div" in label:
            return "dividendo"
    return _inferir_tipo_provento_padrao(ticker)


def normalizar_evento_provento(evento: Dict, ticker_fallback: str = "") -> Dict:
    """
    Normaliza um evento de provento garantindo tipo, bruto, alíquota de IRRF,
    IRRF retido, valor líquido e separação entre data_com e data_pagamento.
    """
    ev = dict(evento)
    ticker = str(ev.get("ticker") or ticker_fallback).strip().upper()
    tipo_provento = _normalizar_rotulo_provento(
        ev.get("tipo_provento") or ev.get("label") or ev.get("corporateAction"),
        ticker,
    )

    if "aliquota_irrf" in ev and ev["aliquota_irrf"] is not None:
        aliquota_irrf = float(ev["aliquota_irrf"])
    else:
        aliquota_irrf = ALIQUOTA_IRRF_JCP if tipo_provento == "jcp" else 0.0

    if "valor_bruto" in ev and ev["valor_bruto"] is not None:
        valor_bruto = float(ev["valor_bruto"] or 0.0)
    else:
        valor_bruto = float(ev.get("amount", ev.get("unit", 0.0)) or 0.0)

    if "irrf" in ev and ev["irrf"] is not None:
        irrf = float(ev["irrf"] or 0.0)
    else:
        irrf = round(valor_bruto * aliquota_irrf, 6)

    if "valor_liquido" in ev and ev["valor_liquido"] is not None:
        valor_liquido = float(ev["valor_liquido"] or 0.0)
    else:
        valor_liquido = round(valor_bruto - irrf, 6)

    data_orig, dt_orig = _formatar_data_evento(ev.get("data"))
    if not dt_orig and isinstance(ev.get("dt"), datetime):
        dt_orig = ev["dt"]
        data_orig = data_orig or dt_orig.strftime("%d/%m/%Y")

    data_com_raw, dt_com = _formatar_data_evento(ev.get("data_com"))
    data_pgto_raw, dt_pgto = _formatar_data_evento(ev.get("data_pagamento"))

    if not data_pgto_raw:
        data_pgto_raw = data_orig or data_com_raw
        dt_pgto = dt_orig or dt_com
    if not data_com_raw:
        data_com_raw = data_orig or data_pgto_raw
        dt_com = dt_orig or dt_pgto

    data_final = data_pgto_raw or data_orig
    dt_final = dt_pgto or dt_orig or dt_com

    if dt_pgto:
        mes_ano = dt_pgto.strftime("%m/%Y")
        timestamp = int(dt_pgto.timestamp())
    else:
        mes_ano_orig = str(ev.get("mes_ano") or "").strip()
        mes_ano = mes_ano_orig or (dt_final.strftime("%m/%Y") if dt_final else "")
        ts_orig = ev.get("timestamp")
        if ts_orig is not None:
            timestamp = int(ts_orig)
        elif dt_final:
            timestamp = int(dt_final.timestamp())
        else:
            timestamp = 0

    ev.update({
        "ticker": ticker,
        "data_com": data_com_raw,
        "data_pagamento": data_pgto_raw,
        "data": data_final,
        "mes_ano": mes_ano,
        "dt": dt_final,
        "timestamp": timestamp,
        "tipo_provento": tipo_provento,
        "aliquota_irrf": aliquota_irrf,
        "valor_bruto": valor_bruto,
        "irrf": irrf,
        "valor_liquido": valor_liquido,
        "amount": valor_liquido,
        "cnpj_fonte": str(ev.get("cnpj_fonte", "") or ""),
        "empresa_fonte": str(ev.get("empresa_fonte", "") or ""),
    })
    return ev


def _b3_get_json(endpoint: str, payload: Dict) -> object:
    """Consulta um endpoint JSON público da B3 com parâmetros codificados em Base64."""
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    url = f"https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall/{endpoint}/{encoded}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
    )
    with urllib.request.urlopen(req, timeout=4) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _inferir_classe_acao_por_ticker(ticker: str) -> str:
    clean = (ticker or "").strip().upper()
    if clean.endswith("3"):
        return "ON"
    if clean.endswith(("4", "5", "6", "7", "8")):
        return "PN"
    if clean.endswith("11"):
        return "UNT"
    return ""


def _inferir_classe_acao_por_isin(isin: object) -> str:
    raw = str(isin or "").strip().upper()
    if "ACNOR" in raw:
        return "ON"
    if "ACNPR" in raw:
        return "PN"
    if "CDA" in raw:
        return "UNT"
    return ""


def _inferir_classe_acao_por_typestock(type_stock: object) -> str:
    raw = str(type_stock or "").strip().upper()
    if raw == "ON":
        return "ON"
    if raw.startswith("PN"):
        return "PN"
    if raw == "UNT":
        return "UNT"
    return ""


def _filtrar_e_deduplicar_eventos_b3(ticker: str, eventos: List[Dict]) -> List[Dict]:
    """
    Filtra eventos da B3 pela classe da ação do ticker (ON/PN/UNT quando disponível)
    e remove duplicidades entre GetListedSupplementCompany e GetListedCashDividends,
    preservando entradas que possuem data_pagamento preenchida.
    """
    classe_alvo = _inferir_classe_acao_por_ticker(ticker)
    if classe_alvo and any(ev.get("classe_acao") == classe_alvo for ev in eventos):
        filtrados = [
            ev for ev in eventos
            if ev.get("classe_acao") in (classe_alvo, "")
        ]
    else:
        filtrados = list(eventos)

    com_pgto_chaves = {
        (ev["data_com"], ev["tipo_provento"], round(float(ev["rate"]), 6))
        for ev in filtrados
        if str(ev.get("data_pagamento") or "").strip()
    }

    dedup: List[Dict] = []
    vistos: set = set()
    for ev in filtrados:
        pgto = str(ev.get("data_pagamento") or "").strip()
        chave_base = (ev["data_com"], ev["tipo_provento"], round(float(ev["rate"]), 6))
        if not pgto and chave_base in com_pgto_chaves:
            continue
        chave_completa = (*chave_base, pgto)
        if chave_completa in vistos:
            continue
        vistos.add(chave_completa)
        dedup.append(ev)

    return dedup


def _consultar_metadados_proventos_b3(ticker: str) -> Dict:
    """
    Consulta metadados da empresa e histórico de proventos na B3 para classificar
    eventos em Dividendo vs. JCP e enriquecer CNPJ/Razão Social para o IRPF.
    """
    clean = (ticker or "").strip().upper()
    issuing_root = "".join(ch for ch in clean if ch.isalpha())[:4] or clean[:4]
    if not issuing_root:
        return {}

    with _B3_CACHE_LOCK:
        if issuing_root in _B3_CORPORATE_CACHE:
            return _B3_CORPORATE_CACHE[issuing_root]

    info: Dict = {"empresa": "", "cnpj": "", "eventos": []}
    try:
        comp_data = _b3_get_json(
            "GetInitialCompanies",
            {"language": "pt-br", "pageNumber": 1, "pageSize": 20, "company": issuing_root},
        )
        results = comp_data.get("results", []) if isinstance(comp_data, dict) else []
        match = next(
            (c for c in results if str(c.get("issuingCompany", "")).strip().upper() == issuing_root),
            None,
        )
        if not match:
            with _B3_CACHE_LOCK:
                _B3_CORPORATE_CACHE[issuing_root] = info
            return info

        info["empresa"] = str(match.get("companyName", "") or "").strip()
        info["cnpj"] = _formatar_cnpj(match.get("cnpj", ""))
        trading_name = str(match.get("tradingName", "") or "").strip()

        eventos: List[Dict] = []

        # 1. Eventos recentes em GetListedSupplementCompany
        try:
            supp_data = _b3_get_json(
                "GetListedSupplementCompany",
                {"issuingCompany": issuing_root, "language": "pt-br"},
            )
            if isinstance(supp_data, list) and supp_data:
                for item in supp_data[0].get("cashDividends", []) or []:
                    dt_ev = parse_date(str(item.get("lastDatePrior", "")))
                    dt_pgto = _parse_b3_payment_date(item.get("paymentDate"))
                    rate = _parse_br_float(item.get("rate"))
                    if dt_ev and rate > 0:
                        eventos.append({
                            "dt": dt_ev,
                            "data_com": dt_ev.strftime("%d/%m/%Y"),
                            "data_pagamento": dt_pgto.strftime("%d/%m/%Y") if dt_pgto else "",
                            "rate": rate,
                            "tipo_provento": _normalizar_rotulo_provento(item.get("label"), clean),
                            "classe_acao": _inferir_classe_acao_por_isin(
                                item.get("isinCode") or item.get("assetIssued")
                            ),
                        })
        except Exception:
            pass

        # 2. Histórico mais amplo em GetListedCashDividends
        if trading_name:
            try:
                cash_data = _b3_get_json(
                    "GetListedCashDividends",
                    {
                        "language": "pt-br",
                        "pageNumber": 1,
                        "pageSize": 100,
                        "tradingName": trading_name,
                    },
                )
                for item in (cash_data.get("results", []) if isinstance(cash_data, dict) else []):
                    dt_ev = parse_date(str(item.get("lastDatePriorEx", "")))
                    dt_pgto = _parse_b3_payment_date(item.get("paymentDate"))
                    rate = _parse_br_float(item.get("valueCash"))
                    if dt_ev and rate > 0:
                        eventos.append({
                            "dt": dt_ev,
                            "data_com": dt_ev.strftime("%d/%m/%Y"),
                            "data_pagamento": dt_pgto.strftime("%d/%m/%Y") if dt_pgto else "",
                            "rate": rate,
                            "tipo_provento": _normalizar_rotulo_provento(item.get("corporateAction"), clean),
                            "classe_acao": _inferir_classe_acao_por_typestock(item.get("typeStock")),
                        })
            except Exception:
                pass

        info["eventos"] = eventos
    except Exception:
        return {}

    with _B3_CACHE_LOCK:
        _B3_CORPORATE_CACHE[issuing_root] = info
    return info


def _resolver_eventos_yahoo_com_b3(
    ticker: str, dt_yahoo: datetime, amount_yahoo: float, b3_info: Dict
) -> List[Tuple[str, str, str, str, str, float]]:
    """
    Faz o casamento de um evento do Yahoo Finance com os proventos da B3.
    Quando o Yahoo agrega múltiplas parcelas da mesma Data Com em um único valor,
    desmembra nos eventos individuais da B3 com suas respectivas datas de pagamento
    e tipos (Dividendo, JCP, Rendimento).
    Retorna lista de (tipo_provento, cnpj_fonte, empresa_fonte, data_com, data_pagamento, valor_bruto).
    """
    cnpj = str(b3_info.get("cnpj", "") or "")
    empresa = str(b3_info.get("empresa", "") or "")
    fallback_data = dt_yahoo.strftime("%d/%m/%Y")
    eventos_brutos = b3_info.get("eventos") or []

    if not eventos_brutos:
        return [(_inferir_tipo_provento_padrao(ticker), cnpj, empresa, fallback_data, fallback_data, amount_yahoo)]

    eventos = _filtrar_e_deduplicar_eventos_b3(ticker, eventos_brutos)

    melhores_data_taxa = []
    for ev in eventos:
        diff_dias = abs((dt_yahoo - ev["dt"]).days)
        diff_taxa = abs(amount_yahoo - ev["rate"])
        tol_taxa = max(0.002, ev["rate"] * 0.05)
        if diff_dias <= 35 and diff_taxa <= tol_taxa:
            melhores_data_taxa.append((diff_dias, diff_taxa, ev))

    if melhores_data_taxa:
        melhores_data_taxa.sort(key=lambda item: (item[0], item[1]))
        melhor_ev = melhores_data_taxa[0][2]
        data_com = str(melhor_ev.get("data_com") or "").strip() or fallback_data
        data_pgto = str(melhor_ev.get("data_pagamento") or "").strip() or fallback_data
        return [(melhor_ev["tipo_provento"], cnpj, empresa, data_com, data_pgto, amount_yahoo)]

    # Desmembramento: Yahoo frequentemente agrega parcelas diferentes da mesma Data Com
    grupos_por_data_com: Dict[str, List[Dict]] = {}
    for ev in eventos:
        if abs((dt_yahoo - ev["dt"]).days) <= 10:
            grupos_por_data_com.setdefault(ev["data_com"], []).append(ev)

    grupos_casados = []
    for data_com_chave, grupo in grupos_por_data_com.items():
        if len(grupo) < 2:
            continue
        soma_grupo = sum(float(ev["rate"]) for ev in grupo)
        tol_soma = max(0.002, soma_grupo * 0.02)
        diff_soma = abs(amount_yahoo - soma_grupo)
        if diff_soma <= tol_soma:
            diff_dias = abs((dt_yahoo - grupo[0]["dt"]).days)
            grupos_casados.append((diff_dias, diff_soma, data_com_chave, grupo))

    if grupos_casados:
        grupos_casados.sort(key=lambda item: (item[0], item[1]))
        _, _, data_com_casada, grupo_casado = grupos_casados[0]
        desmembrados: List[Tuple[str, str, str, str, str, float]] = []
        for ev in grupo_casado:
            data_com = str(ev.get("data_com") or "").strip() or data_com_casada or fallback_data
            data_pgto = str(ev.get("data_pagamento") or "").strip() or fallback_data
            desmembrados.append(
                (ev["tipo_provento"], cnpj, empresa, data_com, data_pgto, round(float(ev["rate"]), 6))
            )
        return desmembrados

    # Fallback para pagamentos mensais recorrentes (ex.: JCP mensal com mesma taxa)
    tipos_taxa_exata = {
        ev["tipo_provento"]
        for ev in eventos
        if abs(amount_yahoo - ev["rate"]) <= max(0.0005, ev["rate"] * 0.01)
    }
    if len(tipos_taxa_exata) == 1:
        return [(next(iter(tipos_taxa_exata)), cnpj, empresa, fallback_data, fallback_data, amount_yahoo)]

    return [(_inferir_tipo_provento_padrao(ticker), cnpj, empresa, fallback_data, fallback_data, amount_yahoo)]


def _classificar_evento_yahoo_com_b3(
    ticker: str, dt_yahoo: datetime, amount_yahoo: float, b3_info: Dict
) -> Tuple[str, str, str, str, str]:
    """
    Wrapper de compatibilidade que retorna apenas a primeira classificação B3
    no formato (tipo_provento, cnpj_fonte, empresa_fonte, data_com, data_pagamento).
    """
    primeiro = _resolver_eventos_yahoo_com_b3(ticker, dt_yahoo, amount_yahoo, b3_info)[0]
    return primeiro[0], primeiro[1], primeiro[2], primeiro[3], primeiro[4]


def get_dividends_for_ticker(ticker: str) -> List[Dict]:
    """
    Retorna lista de proventos pagos enriquecida com tipo ('dividendo', 'jcp' ou 'rendimento'),
    data_com, data_pagamento, valor bruto, IRRF retido na fonte (15% no JCP) e valor líquido.
    """
    clean = ticker.strip().upper()
    yahoo_ticker = f"{clean}.SA" if not clean.endswith(".SA") else clean

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_ticker}?events=div&interval=1d&range=2y"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    )

    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode())
            events = data["chart"]["result"][0].get("events", {})
            divs = events.get("dividends", {})

            b3_info = _consultar_metadados_proventos_b3(clean) if divs else {}

            result = []
            for ts_str, item in divs.items():
                ts = int(ts_str)
                dt = datetime.fromtimestamp(ts)
                amt_bruto = float(item.get("amount", 0.0))
                if amt_bruto > 0:
                    for (
                        tipo_provento,
                        cnpj_fonte,
                        empresa_fonte,
                        data_com,
                        data_pagamento,
                        valor_bruto_item,
                    ) in _resolver_eventos_yahoo_com_b3(clean, dt, amt_bruto, b3_info):
                        dt_pgto = parse_date(data_pagamento) or dt
                        evento_norm = normalizar_evento_provento({
                            "ticker": clean,
                            "data_com": data_com,
                            "data_pagamento": data_pagamento,
                            "data": dt_pgto.strftime("%d/%m/%Y"),
                            "mes_ano": dt_pgto.strftime("%m/%Y"),
                            "dt": dt_pgto,
                            "timestamp": int(dt_pgto.timestamp()),
                            "valor_bruto": valor_bruto_item,
                            "tipo_provento": tipo_provento,
                            "cnpj_fonte": cnpj_fonte,
                            "empresa_fonte": empresa_fonte,
                        }, clean)
                        result.append(evento_norm)

            result.sort(key=lambda x: x["timestamp"], reverse=True)
            return result
    except Exception:
        return []


def extrair_tickers_historicos(transactions: List[Transaction]) -> List[str]:
    """
    Extrai todos os tickers históricos únicos (em maiúsculas e ordenados) a partir
    das transações, incluindo ativos já encerrados (vendidos totalmente) e ambos
    os lados de operações de conversão no formato 'ORIGEM->DESTINO'.
    """
    tickers: set[str] = set()
    for tx in transactions or []:
        raw_ticker = str(getattr(tx, "ticker", "") or "").strip().upper()
        if not raw_ticker:
            continue
        if "->" in raw_ticker:
            for parte in raw_ticker.split("->"):
                limpo = parte.strip().upper()
                if limpo:
                    tickers.add(limpo)
        else:
            tickers.add(raw_ticker)
    return sorted(tickers)


def fetch_all_dividends(tickers: list) -> Dict[str, List[Dict]]:
    unique_tickers = list(set([t.strip().upper() for t in tickers if t]))
    dividends_by_ticker = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        future_to_ticker = {executor.submit(get_dividends_for_ticker, t): t for t in unique_tickers}
        for future in concurrent.futures.as_completed(future_to_ticker):
            ticker = future_to_ticker[future]
            try:
                dividends_by_ticker[ticker] = future.result()
            except Exception:
                dividends_by_ticker[ticker] = []

    return dividends_by_ticker


def calculate_historical_dividends(transactions: List[Transaction], dividends_by_ticker: Dict[str, List[Dict]]):
    """
    Calcula quanto foi recebido em cada evento de provento,
    considerando a quantidade exata de cotas que o investidor possuía
    até a data daquele evento e diferenciando Dividendo vs. JCP (15% IRRF).
    """
    # 1. Trata e ordena transações cronologicamente
    # Para transações sem data, assume a ordem de inserção
    parsed_txs = []
    default_dt = datetime(2020, 1, 1)

    for idx, tx in enumerate(transactions):
        dt = parse_date(tx.data) or default_dt
        parsed_txs.append((dt, idx, tx))

    # Ordena por data e índice original
    parsed_txs.sort(key=lambda x: (x[0], x[1]))

    all_payments = []
    monthly_stats = {}  # mes_ano -> {'total': float, 'total_bruto': float, 'total_irrf': float, 'total_liquido': float, 'ativos': set(), 'timestamp': int}

    for ticker, div_list in dividends_by_ticker.items():
        clean_ticker = str(ticker).strip().upper()
        for d in div_list:
            ev = normalizar_evento_provento(d, clean_ticker)
            dt_com = parse_date(ev.get("data_com")) or ev.get("dt") or parse_date(ev.get("data"))
            if not dt_com:
                continue

            dt_pgto = parse_date(ev.get("data_pagamento")) or ev.get("dt") or parse_date(ev.get("data")) or dt_com
            data_com_str = ev.get("data_com") or dt_com.strftime("%d/%m/%Y")
            data_pgto_str = ev.get("data_pagamento") or dt_pgto.strftime("%d/%m/%Y")
            mes_ano = dt_pgto.strftime("%m/%Y")
            ts_pgto = ev.get("timestamp") or int(dt_pgto.timestamp())

            # Calcular posição da carteira até data_com considerando compras, vendas e eventos corporativos
            qtd_por_ticker: Dict[str, float] = {}

            for tx_dt, _, tx in parsed_txs:
                if tx_dt > dt_com:
                    continue
                if tx.operacao == "compra":
                    qtd_por_ticker[tx.ticker] = qtd_por_ticker.get(tx.ticker, 0.0) + tx.quantidade
                elif tx.operacao == "venda":
                    nova_qtd = qtd_por_ticker.get(tx.ticker, 0.0) - tx.quantidade
                    qtd_por_ticker[tx.ticker] = 0.0 if nova_qtd <= 0.0001 else nova_qtd
                elif tx.operacao in ("desdobramento", "agrupamento"):
                    if tx.quantidade > 0 and tx.ticker in qtd_por_ticker:
                        qtd_por_ticker[tx.ticker] *= tx.quantidade
                elif tx.operacao == "conversao" and "->" in tx.ticker:
                    origem, destino = [p.strip().upper() for p in tx.ticker.split("->", 1)]
                    fator = tx.quantidade if tx.quantidade > 0 else 1.0
                    qtd_orig = qtd_por_ticker.get(origem, 0.0)
                    if qtd_orig > 0:
                        qtd_por_ticker[origem] = 0.0
                        qtd_por_ticker[destino] = qtd_por_ticker.get(destino, 0.0) + qtd_orig * fator

            qtd_na_epoca = qtd_por_ticker.get(clean_ticker, 0.0)

            if qtd_na_epoca > 0:
                unit_bruto = ev["valor_bruto"]
                unit_irrf = ev["irrf"]
                unit_liquido = ev["valor_liquido"]

                total_bruto = round(qtd_na_epoca * unit_bruto, 6)
                total_irrf = round(qtd_na_epoca * unit_irrf, 6)
                total_liquido = round(qtd_na_epoca * unit_liquido, 6)

                all_payments.append({
                    "data": data_pgto_str,
                    "data_com": data_com_str,
                    "data_pagamento": data_pgto_str,
                    "mes_ano": mes_ano,
                    "timestamp": ts_pgto,
                    "ticker": clean_ticker,
                    "qtd": qtd_na_epoca,
                    "tipo_provento": ev["tipo_provento"],
                    "aliquota_irrf": ev["aliquota_irrf"],
                    "unit_bruto": unit_bruto,
                    "unit_irrf": unit_irrf,
                    "unit_liquido": unit_liquido,
                    "unit": unit_liquido,
                    "valor_bruto": total_bruto,
                    "irrf": total_irrf,
                    "valor_liquido": total_liquido,
                    "total_bruto": total_bruto,
                    "total_irrf": total_irrf,
                    "total_liquido": total_liquido,
                    "total": total_liquido,
                    "cnpj_fonte": ev["cnpj_fonte"],
                    "empresa_fonte": ev["empresa_fonte"],
                })

                if mes_ano not in monthly_stats:
                    monthly_stats[mes_ano] = {
                        "total": 0.0,
                        "total_bruto": 0.0,
                        "total_irrf": 0.0,
                        "total_liquido": 0.0,
                        "ativos": set(),
                        "timestamp": ts_pgto,
                    }
                monthly_stats[mes_ano]["total"] += total_liquido
                monthly_stats[mes_ano]["total_bruto"] += total_bruto
                monthly_stats[mes_ano]["total_irrf"] += total_irrf
                monthly_stats[mes_ano]["total_liquido"] += total_liquido
                monthly_stats[mes_ano]["ativos"].add(clean_ticker)

    all_payments.sort(key=lambda x: x["timestamp"], reverse=True)
    return all_payments, monthly_stats
