"""
Módulo para ler, salvar, editar e excluir movimentações no Excel (investimento.xlsx)
"""

import os
from datetime import datetime, date
import openpyxl
from typing import Dict, List, Tuple, Optional
from invest_ai.core.engine import Transaction
from invest_ai.config import DEFAULT_EXCEL_PATH
from invest_ai.services.dividends_service import normalizar_evento_provento, parse_date


PROVENTOS_HEADERS = [
    "Data Com",
    "Data Pagamento",
    "Mês/Ano",
    "Ticker",
    "Tipo",
    "Unit Bruto",
    "Unit IRRF",
    "Unit Líquido",
    "CNPJ Fonte",
    "Empresa Fonte",
    "Manual",
]


def normalizar_data_br(data_val: any) -> str:
    """
    Normaliza formatos de data (datetime, date, YYYY-MM-DD ou DD/MM/YYYY)
    para o formato padrão brasileiro DD/MM/AAAA.
    """
    if not data_val:
        return ""
    if isinstance(data_val, (datetime, date)):
        return data_val.strftime("%d/%m/%Y")

    val_str = str(data_val).strip()
    if not val_str:
        return ""

    # Se for YYYY-MM-DD (com ou sem horário)
    if "-" in val_str:
        data_pura = val_str.split()[0]
        partes = data_pura.split("-")
        if len(partes) == 3 and len(partes[0]) == 4:
            try:
                dt = datetime.strptime(data_pura, "%Y-%m-%d")
                return dt.strftime("%d/%m/%Y")
            except ValueError:
                pass

    # Se já for DD/MM/YYYY (com ou sem horário)
    if "/" in val_str:
        data_pura = val_str.split()[0]
        partes = data_pura.split("/")
        if len(partes) == 3:
            try:
                dt = datetime.strptime(data_pura, "%d/%m/%Y")
                return dt.strftime("%d/%m/%Y")
            except ValueError:
                pass

    return val_str


def find_duplicate_transaction_index(
    tx: Transaction,
    existing_transactions: List[Transaction],
) -> Optional[int]:
    """
    Retorna o índice da primeira transação em `existing_transactions` que
    corresponde a `tx` (ticker, operação, data normalizada DD/MM/AAAA, quantidade
    e valores), ou None se não houver correspondência.
    """
    tx_data_norm = normalizar_data_br(tx.data)
    tx_ticker = tx.ticker.strip().upper()
    tx_operacao = tx.operacao.strip().lower()

    for idx, ext in enumerate(existing_transactions):
        if ext.ticker.strip().upper() != tx_ticker:
            continue
        if ext.operacao.strip().lower() != tx_operacao:
            continue
        if normalizar_data_br(ext.data) != tx_data_norm:
            continue
        if abs(ext.quantidade - tx.quantidade) > 0.0001:
            continue
        # Tolerância de 0.005 absorve apenas ruído de ponto flutuante sem confundir diferenças de R$ 0,01
        valor_total_match = abs(ext.valor_total - tx.valor_total) <= 0.005
        valor_unit_match = abs(ext.valor_unitario - tx.valor_unitario) <= 0.005
        if valor_total_match or valor_unit_match:
            return idx

    return None


def is_duplicate_transaction(tx: Transaction, existing_transactions: List[Transaction]) -> bool:
    """
    Verifica se uma transação já existe em uma lista de transações da planilha.
    Compara ticker, operação, data normalizada (DD/MM/AAAA), quantidade e valores.
    """
    return find_duplicate_transaction_index(tx, existing_transactions) is not None


def load_transactions_from_excel(filepath: str = DEFAULT_EXCEL_PATH) -> List[Transaction]:
    if not os.path.exists(filepath):
        return []

    wb = openpyxl.load_workbook(filepath, data_only=True)
    
    target_sheet = None
    for name in wb.sheetnames:
        if 'movimenta' in name.lower():
            target_sheet = wb[name]
            break
    if target_sheet is None and len(wb.sheetnames) > 1:
        target_sheet = wb.sheetnames[1]
    elif target_sheet is None:
        target_sheet = wb.active

    transactions = []
    header = [str(c).lower().strip() if c else "" for c in next(target_sheet.iter_rows(values_only=True))]
    
    col_cota = 0
    col_qtd = 1
    col_total = 2
    col_unit = 3
    col_tag = 4
    col_operacao = 5
    col_data = 6 if len(header) > 6 else -1

    for row_idx, row in enumerate(target_sheet.iter_rows(values_only=True, min_row=2), 2):
        if not any(row):
            continue
        cota = str(row[col_cota]).strip() if row[col_cota] else ""
        if not cota or cota.lower() == 'cota':
            continue

        try:
            qtd = float(row[col_qtd]) if row[col_qtd] is not None else 0.0
            total = float(row[col_total]) if row[col_total] is not None else 0.0
            unit = float(row[col_unit]) if row[col_unit] is not None else (total / qtd if qtd else 0.0)
            tag = str(row[col_tag]).lower().strip() if len(row) > col_tag and row[col_tag] else "fii"
            operacao = str(row[col_operacao]).lower().strip() if len(row) > col_operacao and row[col_operacao] else "compra"
            
            if 'venda' in operacao:
                operacao = 'venda'
            elif 'desdobramento' in operacao or 'split' in operacao:
                operacao = 'desdobramento'
            elif 'agrupamento' in operacao or 'inplit' in operacao:
                operacao = 'agrupamento'
            elif 'conversao' in operacao or 'conversão' in operacao or 'incorporacao' in operacao or 'incorporação' in operacao:
                operacao = 'conversao'
            else:
                operacao = 'compra'

            if 'a' in tag and 'o' in tag:
                tag = 'ação'
            elif 'etf' in tag:
                tag = 'etf'
            elif 'bdr' in tag:
                tag = 'bdr'
            else:
                tag = 'fii'

            data_str = ""
            if col_data != -1 and len(row) > col_data and row[col_data] is not None:
                data_str = normalizar_data_br(row[col_data])

            tx = Transaction(
                id=row_idx,  # guarda o número da linha no Excel para edição/exclusão direta
                data=data_str,
                ticker=cota,
                tipo_ativo=tag,
                operacao=operacao,
                quantidade=qtd,
                valor_total=total,
                valor_unitario=unit
            )
            transactions.append(tx)
        except Exception as e:
            print(f"Erro ao ler linha {row_idx}: {e}")

    return transactions


def save_transaction_to_excel(
    tx: Transaction,
    filepath: str = DEFAULT_EXCEL_PATH,
    prevent_duplicates: bool = True
) -> bool:
    """
    Salva uma transação no Excel mantendo a data no formato DD/MM/AAAA.
    Se prevent_duplicates for True, evita duplicar operações idênticas na planilha.
    Retorna True se gravado, False se ignorado por duplicidade.
    """
    if prevent_duplicates and os.path.exists(filepath):
        existentes = load_transactions_from_excel(filepath)
        if is_duplicate_transaction(tx, existentes):
            return False

    if not os.path.exists(filepath):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "movimentações"
        ws.append(["Cota", "quantidade", "valor total", "valor da cota", "tag", "operação", "data"])
    else:
        wb = openpyxl.load_workbook(filepath)
        ws = _get_movimentacoes_sheet(wb)

    data_formatada = normalizar_data_br(tx.data)
    ws.append([
        tx.ticker.lower(),
        tx.quantidade,
        round(tx.valor_total, 2),
        round(tx.valor_unitario, 4),
        tx.tipo_ativo,
        tx.operacao,
        data_formatada
    ])
    wb.save(filepath)
    return True


def save_transactions_batch_to_excel(
    txs: List[Transaction],
    filepath: str = DEFAULT_EXCEL_PATH,
    prevent_duplicates: bool = True
) -> Tuple[int, int]:
    """
    Salva uma lista de transações em lote no Excel com formato DD/MM/AAAA.
    Faz verificação 1-para-1 contra as transações já existentes na planilha
    antes deste lote, preservando execuções parciais legítimas na mesma nota.
    Retorna: (total_salvas, total_duplicadas_ignoradas).
    """
    if not txs:
        return 0, 0

    if not os.path.exists(filepath):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "movimentações"
        ws.append(["Cota", "quantidade", "valor total", "valor da cota", "tag", "operação", "data"])
        existentes: List[Transaction] = []
    else:
        wb = openpyxl.load_workbook(filepath)
        ws = _get_movimentacoes_sheet(wb)
        existentes = load_transactions_from_excel(filepath) if prevent_duplicates else []

    existentes_restantes = list(existentes)
    salvas = 0
    duplicadas = 0

    for tx in txs:
        if prevent_duplicates:
            dup_idx = find_duplicate_transaction_index(tx, existentes_restantes)
            if dup_idx is not None:
                existentes_restantes.pop(dup_idx)
                duplicadas += 1
                continue

        data_formatada = normalizar_data_br(tx.data)
        ws.append([
            tx.ticker.lower(),
            tx.quantidade,
            round(tx.valor_total, 2),
            round(tx.valor_unitario, 4),
            tx.tipo_ativo,
            tx.operacao,
            data_formatada
        ])
        salvas += 1

    if salvas > 0:
        wb.save(filepath)

    return salvas, duplicadas


def normalizar_todas_datas_planilha(filepath: str = DEFAULT_EXCEL_PATH) -> int:
    """
    Higieniza a planilha de movimentações existente, convertendo quaisquer datas
    em formato YYYY-MM-DD para o formato padrão brasileiro DD/MM/AAAA.
    Retorna a quantidade de células corrigidas.
    """
    if not os.path.exists(filepath):
        return 0

    wb = openpyxl.load_workbook(filepath)
    ws = _get_movimentacoes_sheet(wb)

    header = [str(c).lower().strip() if c else "" for c in next(ws.iter_rows(values_only=True))]
    col_data_idx = -1
    for idx, h in enumerate(header, 1):
        if "data" in h:
            col_data_idx = idx
            break
    if col_data_idx == -1 and len(header) >= 7:
        col_data_idx = 7

    if col_data_idx == -1:
        return 0

    corrigidas = 0
    for row in range(2, ws.max_row + 1):
        cell = ws.cell(row=row, column=col_data_idx)
        val = cell.value
        if val is not None:
            val_str = str(val).strip()
            if "-" in val_str:
                norm = normalizar_data_br(val_str)
                if norm != val_str:
                    cell.value = norm
                    corrigidas += 1

    if corrigidas > 0:
        wb.save(filepath)

    return corrigidas


def update_transaction_in_excel(tx: Transaction, filepath: str = DEFAULT_EXCEL_PATH):
    """Atualiza a linha existente correspondente a tx.id no Excel."""
    if not os.path.exists(filepath) or not tx.id:
        return

    wb = openpyxl.load_workbook(filepath)
    ws = _get_movimentacoes_sheet(wb)

    row = tx.id
    ws.cell(row=row, column=1, value=tx.ticker.lower())
    ws.cell(row=row, column=2, value=tx.quantidade)
    ws.cell(row=row, column=3, value=round(tx.valor_total, 2))
    ws.cell(row=row, column=4, value=round(tx.valor_unitario, 4))
    ws.cell(row=row, column=5, value=tx.tipo_ativo)
    ws.cell(row=row, column=6, value=tx.operacao)
    ws.cell(row=row, column=7, value=normalizar_data_br(tx.data))

    wb.save(filepath)


def delete_transaction_from_excel(row_id: int, filepath: str = DEFAULT_EXCEL_PATH):
    """Exclui a linha no Excel e salva."""
    if not os.path.exists(filepath) or not row_id:
        return

    wb = openpyxl.load_workbook(filepath)
    ws = _get_movimentacoes_sheet(wb)
    ws.delete_rows(row_id)
    wb.save(filepath)


def _get_movimentacoes_sheet(wb):
    for name in wb.sheetnames:
        if 'movimenta' in name.lower():
            return wb[name]
    if len(wb.sheetnames) > 1:
        return wb.sheetnames[1]
    return wb.active


def load_paid_darfs(filepath: str = DEFAULT_EXCEL_PATH) -> dict:
    """
    Retorna dicionário com os DARFs pagos:
    { ('10/2026', 'fii'): {'valor': 20.0, 'data_pagamento': '13/10/2026'}, ... }
    """
    if not os.path.exists(filepath):
        return {}

    wb = openpyxl.load_workbook(filepath, data_only=True)
    if "darfs_pagos" not in wb.sheetnames:
        return {}

    ws = wb["darfs_pagos"]
    paid = {}
    for row in ws.iter_rows(values_only=True, min_row=2):
        if not any(row):
            continue
        try:
            mes = str(row[0]).strip()
            tipo = str(row[1]).strip().lower()
            valor = float(row[2]) if row[2] is not None else 0.0
            data_pgto = str(row[3]).strip() if len(row) > 3 and row[3] else ""
            paid[(mes, tipo)] = {"valor": valor, "data_pagamento": data_pgto}
        except Exception:
            pass
    return paid


def record_paid_darf(mes_ano: str, tipo_ativo: str, valor_pago: float, data_pagamento: str, filepath: str = DEFAULT_EXCEL_PATH):
    """
    Registra ou atualiza um pagamento de DARF na aba 'darfs_pagos'.
    """
    if not os.path.exists(filepath):
        wb = openpyxl.Workbook()
    else:
        wb = openpyxl.load_workbook(filepath)

    if "darfs_pagos" not in wb.sheetnames:
        ws = wb.create_sheet("darfs_pagos")
        ws.append(["Mês/Ano", "Tipo de Ativo", "Valor Pago", "Data do Pagamento"])
    else:
        ws = wb["darfs_pagos"]

    # Verifica se já existe esse mês e tipo
    found = False
    for row_idx, row in enumerate(ws.iter_rows(values_only=True, min_row=2), 2):
        if row and str(row[0]).strip() == mes_ano and str(row[1]).strip().lower() == tipo_ativo.lower():
            ws.cell(row=row_idx, column=3, value=round(valor_pago, 2))
            ws.cell(row=row_idx, column=4, value=data_pagamento)
            found = True
            break

    if not found:
        ws.append([mes_ano, tipo_ativo.lower(), round(valor_pago, 2), data_pagamento])

    wb.save(filepath)


def _is_manual_flag(val: object) -> str:
    """Converte indicador de registro manual para 'sim' ou 'não'."""
    texto = str(val or "").strip().lower()
    return "sim" if texto in ("sim", "s", "true", "1", "yes") else "não"


def _parse_optional_float(val: object) -> Optional[float]:
    """Converte número opcional de célula Excel para float, retornando None se vazio."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    texto = str(val).strip()
    if not texto:
        return None
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".")
    elif "," in texto:
        texto = texto.replace(",", ".")
    try:
        return float(texto)
    except ValueError:
        return None


def _is_proventos_v2_header(ws) -> bool:
    """Verifica se a aba 'proventos' já usa o cabeçalho de 11 colunas com Data Com e Data Pagamento."""
    first_row = next(ws.iter_rows(values_only=True, min_row=1, max_row=1), None)
    if not first_row:
        return True
    headers = [str(c or "").strip().lower() for c in first_row]
    return len(headers) >= 11 or ("data com" in headers and "data pagamento" in headers)


def _parse_proventos_row(row: tuple, has_data_com_col: bool) -> Optional[Dict]:
    """Extrai e normaliza os campos de uma linha da aba 'proventos' (suportando layout v1 e v2)."""
    if not row or not any(row):
        return None

    if has_data_com_col:
        data_com_str = normalizar_data_br(row[0]) if len(row) > 0 and row[0] is not None else ""
        data_pgto_str = normalizar_data_br(row[1]) if len(row) > 1 and row[1] is not None else ""
        offset = 1
    else:
        data_com_str = normalizar_data_br(row[0]) if len(row) > 0 and row[0] is not None else ""
        data_pgto_str = data_com_str
        offset = 0

    dt_pgto = parse_date(data_pgto_str) or parse_date(data_com_str)
    dt_com = parse_date(data_com_str) or dt_pgto
    if not dt_pgto or not dt_com:
        return None

    data_com_fmt = dt_com.strftime("%d/%m/%Y")
    data_pgto_fmt = dt_pgto.strftime("%d/%m/%Y")

    mes_ano_raw = str(row[1 + offset]).strip() if len(row) > 1 + offset and row[1 + offset] is not None else ""
    mes_ano = mes_ano_raw if "/" in mes_ano_raw else dt_pgto.strftime("%m/%Y")
    ticker = str(row[2 + offset]).strip().upper() if len(row) > 2 + offset and row[2 + offset] is not None else ""
    if not ticker:
        return None

    tipo = str(row[3 + offset]).strip().lower() if len(row) > 3 + offset and row[3 + offset] is not None else ""
    unit_bruto = _parse_optional_float(row[4 + offset]) if len(row) > 4 + offset else None
    if unit_bruto is None:
        unit_bruto = 0.0
    unit_irrf = _parse_optional_float(row[5 + offset]) if len(row) > 5 + offset else None
    unit_liquido = _parse_optional_float(row[6 + offset]) if len(row) > 6 + offset else None
    cnpj_fonte = str(row[7 + offset]).strip() if len(row) > 7 + offset and row[7 + offset] is not None else ""
    empresa_fonte = str(row[8 + offset]).strip() if len(row) > 8 + offset and row[8 + offset] is not None else ""
    manual = _is_manual_flag(row[9 + offset] if len(row) > 9 + offset else "não")

    raw_ev: Dict = {
        "ticker": ticker,
        "data_com": data_com_fmt,
        "data_pagamento": data_pgto_fmt,
        "data": data_pgto_fmt,
        "mes_ano": mes_ano,
        "dt": dt_pgto,
        "timestamp": int(dt_pgto.timestamp()),
        "tipo_provento": tipo,
        "valor_bruto": unit_bruto,
        "cnpj_fonte": cnpj_fonte,
        "empresa_fonte": empresa_fonte,
        "manual": manual,
    }
    if unit_irrf is not None:
        raw_ev["irrf"] = unit_irrf
    if unit_liquido is not None:
        raw_ev["valor_liquido"] = unit_liquido

    ev_norm = normalizar_evento_provento(raw_ev, ticker)
    ev_norm["manual"] = manual
    return ev_norm


def load_dividends_from_excel(filepath: str = DEFAULT_EXCEL_PATH) -> Dict[str, List[Dict]]:
    """
    Lê os eventos unitários de proventos persistidos na aba 'proventos' do Excel,
    reconstruindo dt/timestamp e aplicando normalizar_evento_provento.
    Retorna {} caso o arquivo ou a aba 'proventos' não exista.
    """
    if not filepath or not os.path.exists(filepath):
        return {}

    wb = openpyxl.load_workbook(filepath, data_only=True)
    if "proventos" not in wb.sheetnames:
        return {}

    ws = wb["proventos"]
    has_data_com_col = _is_proventos_v2_header(ws)
    result: Dict[str, List[Dict]] = {}

    for row in ws.iter_rows(values_only=True, min_row=2):
        try:
            ev_norm = _parse_proventos_row(row, has_data_com_col)
            if ev_norm is not None:
                result.setdefault(ev_norm["ticker"], []).append(ev_norm)
        except Exception:
            continue

    for lista in result.values():
        lista.sort(key=lambda x: x["timestamp"], reverse=True)

    return result


def save_dividends_to_excel(
    dividends_by_ticker: Dict[str, List[Dict]],
    filepath: str = DEFAULT_EXCEL_PATH,
) -> int:
    """
    Faz merge incremental de eventos unitários de proventos na aba 'proventos',
    usando chave única (data_com, data_pagamento, ticker, tipo_provento).
    Preserva integralmente registros marcados com Manual = 'sim' e permite
    enriquecimento de metadados B3 (CNPJ, Empresa e JCP) em linhas automáticas.
    Retorna a quantidade de novos eventos adicionados.
    """
    if not dividends_by_ticker or not filepath:
        return 0

    sheet_created = False
    if not os.path.exists(filepath):
        wb = openpyxl.Workbook()
        ws_mov = wb.active
        ws_mov.title = "movimentações"
        ws_mov.append(["Cota", "quantidade", "valor total", "valor da cota", "tag", "operação", "data"])
        ws = wb.create_sheet("proventos")
        ws.append(PROVENTOS_HEADERS)
        sheet_created = True
    else:
        wb = openpyxl.load_workbook(filepath)
        if "proventos" not in wb.sheetnames:
            ws = wb.create_sheet("proventos")
            ws.append(PROVENTOS_HEADERS)
            sheet_created = True
        else:
            ws = wb["proventos"]
            if not _is_proventos_v2_header(ws):
                linhas_migradas = []
                for row in ws.iter_rows(values_only=True, min_row=2):
                    ev_mig = _parse_proventos_row(row, has_data_com_col=False)
                    if ev_mig is not None:
                        linhas_migradas.append([
                            ev_mig["data_com"],
                            ev_mig["data_pagamento"],
                            ev_mig["mes_ano"],
                            ev_mig["ticker"],
                            ev_mig["tipo_provento"],
                            round(float(ev_mig["valor_bruto"]), 6),
                            round(float(ev_mig["irrf"]), 6),
                            round(float(ev_mig["valor_liquido"]), 6),
                            ev_mig["cnpj_fonte"],
                            ev_mig["empresa_fonte"],
                            ev_mig["manual"],
                        ])
                ws.delete_rows(1, ws.max_row)
                ws.append(PROVENTOS_HEADERS)
                for linha in linhas_migradas:
                    ws.append(linha)
                sheet_created = True

    by_key: Dict[Tuple[str, str, str, str], Dict] = {}
    by_dates_ticker: Dict[Tuple[str, str, str], List[Dict]] = {}
    manuals_by_ticker: Dict[str, List[Dict]] = {}

    for row_idx, row in enumerate(ws.iter_rows(values_only=True, min_row=2), 2):
        if not any(row):
            continue
        r_data_com = normalizar_data_br(row[0]) if len(row) > 0 and row[0] is not None else ""
        r_data_pgto = normalizar_data_br(row[1]) if len(row) > 1 and row[1] is not None else ""
        r_ticker = str(row[3] or "").strip().upper() if len(row) > 3 else ""
        r_tipo = str(row[4] or "").strip().lower() if len(row) > 4 else ""
        if not r_data_com or not r_data_pgto or not r_ticker:
            continue
        r_bruto = _parse_optional_float(row[5]) if len(row) > 5 else None
        r_cnpj = str(row[8] or "").strip() if len(row) > 8 and row[8] is not None else ""
        r_empresa = str(row[9] or "").strip() if len(row) > 9 and row[9] is not None else ""
        r_manual = _is_manual_flag(row[10] if len(row) > 10 else "não")

        info = {
            "row_idx": row_idx,
            "data_com": r_data_com,
            "data_pagamento": r_data_pgto,
            "dt_com": parse_date(r_data_com),
            "dt_pgto": parse_date(r_data_pgto),
            "ticker": r_ticker,
            "tipo": r_tipo,
            "bruto": r_bruto if r_bruto is not None else 0.0,
            "cnpj": r_cnpj,
            "empresa": r_empresa,
            "manual": r_manual,
        }
        by_key[(r_data_com, r_data_pgto, r_ticker, r_tipo)] = info
        by_dates_ticker.setdefault((r_data_com, r_data_pgto, r_ticker), []).append(info)
        if r_manual == "sim":
            manuals_by_ticker.setdefault(r_ticker, []).append(info)

    novos_adicionados = 0
    atualizados = 0

    for ticker, eventos in dividends_by_ticker.items():
        if not eventos:
            continue
        for raw_ev in eventos:
            ev = normalizar_evento_provento(raw_ev, ticker)
            dt_pgto = parse_date(ev.get("data_pagamento") or "") or ev.get("dt") or parse_date(ev.get("data") or "")
            dt_com = parse_date(ev.get("data_com") or "") or dt_pgto
            if not dt_pgto or not dt_com:
                continue

            data_com_fmt = dt_com.strftime("%d/%m/%Y")
            data_pgto_fmt = dt_pgto.strftime("%d/%m/%Y")
            mes_ano = str(ev.get("mes_ano") or "").strip() or dt_pgto.strftime("%m/%Y")
            tkr = ev["ticker"]
            if not tkr:
                continue

            tipo = ev["tipo_provento"]
            unit_bruto = round(float(ev["valor_bruto"]), 6)
            unit_irrf = round(float(ev["irrf"]), 6)
            unit_liquido = round(float(ev["valor_liquido"]), 6)
            cnpj = str(ev.get("cnpj_fonte", "") or "").strip()
            empresa = str(ev.get("empresa_fonte", "") or "").strip()
            manual_in = _is_manual_flag(raw_ev.get("manual", "não"))

            key = (data_com_fmt, data_pgto_fmt, tkr, tipo)
            if key in by_key:
                info = by_key[key]
                if info["manual"] == "sim":
                    continue

                novo_cnpj = cnpj if (cnpj and cnpj != info["cnpj"]) else info["cnpj"]
                nova_empresa = empresa if (empresa and empresa != info["empresa"]) else info["empresa"]
                novo_manual = "sim" if manual_in == "sim" else info["manual"]

                if novo_cnpj != info["cnpj"] or nova_empresa != info["empresa"] or novo_manual != info["manual"]:
                    if novo_cnpj != info["cnpj"]:
                        ws.cell(row=info["row_idx"], column=9, value=novo_cnpj)
                        info["cnpj"] = novo_cnpj
                    if nova_empresa != info["empresa"]:
                        ws.cell(row=info["row_idx"], column=10, value=nova_empresa)
                        info["empresa"] = nova_empresa
                    if novo_manual != info["manual"]:
                        ws.cell(row=info["row_idx"], column=11, value=novo_manual)
                        info["manual"] = novo_manual
                    atualizados += 1
                continue

            existentes_dt = by_dates_ticker.get((data_com_fmt, data_pgto_fmt, tkr), [])
            if any(
                item["manual"] == "sim" and abs(item["bruto"] - unit_bruto) <= 1e-4
                for item in existentes_dt
            ):
                continue

            if manual_in != "sim" and any(
                abs(item["bruto"] - unit_bruto) <= 1e-4
                and (
                    (item["dt_pgto"] and abs((dt_pgto - item["dt_pgto"]).days) <= 15)
                    or (item["dt_com"] and abs((dt_com - item["dt_com"]).days) <= 15)
                )
                for item in manuals_by_ticker.get(tkr, [])
            ):
                continue

            # Enriquecimento automático: dividendo -> jcp para o mesmo evento
            auto_div = next(
                (
                    item
                    for item in existentes_dt
                    if item["manual"] != "sim"
                    and item["tipo"] == "dividendo"
                    and tipo == "jcp"
                    and abs(item["bruto"] - unit_bruto) <= 1e-4
                ),
                None,
            )
            if auto_div is not None:
                row_idx = auto_div["row_idx"]
                novo_cnpj = cnpj or auto_div["cnpj"]
                nova_empresa = empresa or auto_div["empresa"]
                ws.cell(row=row_idx, column=5, value="jcp")
                ws.cell(row=row_idx, column=7, value=unit_irrf)
                ws.cell(row=row_idx, column=8, value=unit_liquido)
                ws.cell(row=row_idx, column=9, value=novo_cnpj)
                ws.cell(row=row_idx, column=10, value=nova_empresa)
                if manual_in == "sim":
                    ws.cell(row=row_idx, column=11, value="sim")
                    auto_div["manual"] = "sim"

                by_key.pop((data_com_fmt, data_pgto_fmt, tkr, "dividendo"), None)
                auto_div["tipo"] = "jcp"
                auto_div["cnpj"] = novo_cnpj
                auto_div["empresa"] = nova_empresa
                by_key[(data_com_fmt, data_pgto_fmt, tkr, "jcp")] = auto_div
                atualizados += 1
                continue

            ws.append([
                data_com_fmt,
                data_pgto_fmt,
                mes_ano,
                tkr,
                tipo,
                unit_bruto,
                unit_irrf,
                unit_liquido,
                cnpj,
                empresa,
                manual_in,
            ])
            info_nova = {
                "row_idx": ws.max_row,
                "data_com": data_com_fmt,
                "data_pagamento": data_pgto_fmt,
                "dt_com": dt_com,
                "dt_pgto": dt_pgto,
                "ticker": tkr,
                "tipo": tipo,
                "bruto": unit_bruto,
                "cnpj": cnpj,
                "empresa": empresa,
                "manual": manual_in,
            }
            by_key[key] = info_nova
            by_dates_ticker.setdefault((data_com_fmt, data_pgto_fmt, tkr), []).append(info_nova)
            if manual_in == "sim":
                manuals_by_ticker.setdefault(tkr, []).append(info_nova)
            novos_adicionados += 1

    if novos_adicionados > 0 or atualizados > 0 or sheet_created:
        wb.save(filepath)

    return novos_adicionados

