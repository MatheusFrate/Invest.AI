"""
Testes automatizados do Módulo de Declaração Anual de IRPF (Marco 2).
Cobre o motor determinístico de corte anual no InvestmentEngine,
a ferramenta gerar_guia_irpf e a integração com assistant_agent via TestModel.
"""

from datetime import datetime
from unittest.mock import MagicMock
import pytest
from pydantic_ai.models.test import TestModel

from invest_ai.agent.deps import InvestContext
from invest_ai.agent.tools import gerar_guia_irpf
from invest_ai.agent.agent import criar_agente_assistente
from invest_ai.core.engine import InvestmentEngine, Transaction
from invest_ai.services.irpf_exporter import (
    exportar_guia_irpf_txt,
    gerar_conteudo_guia_irpf_texto,
)


def test_snapshot_anual_irpf_posicoes_e_zeramento():
    """
    Valida posições em 31/12/2024 e 31/12/2025 com:
    - Compra no ano anterior (2024) + novo aporte em 2025 (PETR4)
    - Venda parcial em 2025 (MXRF11)
    - Venda total em 2025 (VALE3: saldo anterior preservado e saldo atual R$ 0,00)
    - Compra e venda total dentro de 2025 (BOVA11: não deve aparecer em Bens e Direitos)
    - Transações fora de ordem e mistura de formatos DD/MM/YYYY e YYYY-MM-DD
    """
    engine = InvestmentEngine()
    engine.set_transactions([
        # Fora de ordem propositalmente
        Transaction(data="15/06/2025", ticker="PETR4", tipo_ativo="ação", operacao="compra", quantidade=100, valor_unitario=40.0),
        Transaction(data="2024-03-10", ticker="PETR4", tipo_ativo="ação", operacao="compra", quantidade=100, valor_unitario=30.0),
        Transaction(data="10/05/2024", ticker="MXRF11", tipo_ativo="fii", operacao="compra", quantidade=200, valor_unitario=10.0),
        Transaction(data="2025-08-20", ticker="MXRF11", tipo_ativo="fii", operacao="venda", quantidade=50, valor_unitario=11.0),
        Transaction(data="2024-11-05", ticker="VALE3", tipo_ativo="ação", operacao="compra", quantidade=50, valor_unitario=60.0),
        Transaction(data="20/04/2025", ticker="VALE3", tipo_ativo="ação", operacao="venda", quantidade=50, valor_unitario=70.0),
        Transaction(data="2025-02-01", ticker="BOVA11", tipo_ativo="etf", operacao="compra", quantidade=10, valor_unitario=120.0),
        Transaction(data="2025-09-01", ticker="BOVA11", tipo_ativo="etf", operacao="venda", quantidade=10, valor_unitario=130.0),
        Transaction(data="2025-03-15", ticker="IVVB11", tipo_ativo="etf", operacao="compra", quantidade=10, valor_unitario=300.0),
        Transaction(data="2025-04-10", ticker="AAPL34", tipo_ativo="bdr", operacao="compra", quantidade=20, valor_unitario=50.0),
        # Transação de 2026 deve ser ignorada no snapshot de 2025
        Transaction(data="2026-01-10", ticker="PETR4", tipo_ativo="ação", operacao="compra", quantidade=500, valor_unitario=50.0),
    ])

    snap = engine.gerar_snapshot_anual_irpf(2025)
    assert snap["ano"] == 2025
    assert snap["ano_anterior"] == 2024

    bens = {item["ticker"]: item for item in snap["bens_e_direitos"]}

    # BOVA11 foi comprado e zerado em 2025 -> não entra em Bens e Direitos
    assert "BOVA11" not in bens

    # PETR4: 100 @ 30 em 2024; +100 @ 40 em 2025 -> 200 @ 35 (R$ 7.000,00)
    petr = bens["PETR4"]
    assert petr["grupo_rfb"] == "03 - Participações Societárias"
    assert petr["codigo_rfb"] == "01 - Ações (inclusive as listadas em bolsa)"
    assert petr["quantidade_ano_anterior"] == 100.0
    assert petr["custo_total_ano_anterior"] == 3000.0
    assert petr["quantidade_ano_atual"] == 200.0
    assert petr["preco_medio_ano_atual"] == 35.0
    assert petr["custo_total_ano_atual"] == 7000.0

    # MXRF11: 200 @ 10 em 2024; venda de 50 em 2025 -> 150 @ 10 (R$ 1.500,00)
    mxrf = bens["MXRF11"]
    assert mxrf["grupo_rfb"] == "07 - Fundos"
    assert mxrf["codigo_rfb"] == "03 - Fundos de Investimento Imobiliário (FII)"
    assert mxrf["quantidade_ano_anterior"] == 200.0
    assert mxrf["custo_total_ano_anterior"] == 2000.0
    assert mxrf["quantidade_ano_atual"] == 150.0
    assert mxrf["custo_total_ano_atual"] == 1500.0

    # VALE3: 50 @ 60 em 2024 (R$ 3.000,00); vendida totalmente em 2025 -> saldo 0,00
    vale = bens["VALE3"]
    assert vale["quantidade_ano_anterior"] == 50.0
    assert vale["custo_total_ano_anterior"] == 3000.0
    assert vale["quantidade_ano_atual"] == 0.0
    assert vale["custo_total_ano_atual"] == 0.0

    # IVVB11 (ETF) e AAPL34 (BDR): mapeamento oficial RFB
    assert bens["IVVB11"]["grupo_rfb"] == "07 - Fundos"
    assert bens["IVVB11"]["codigo_rfb"] == "09 - Demais Fundos de Índice de Mercado (ETF)"
    assert bens["AAPL34"]["grupo_rfb"] == "04 - Aplicações e Investimentos"
    assert bens["AAPL34"]["codigo_rfb"] == "04 - Ativos negociados em bolsa no exterior / BDRs"


def test_snapshot_anual_irpf_renda_variavel_e_prejuizo_transportado():
    """
    Valida apuração mensal de Renda Variável do ano-calendário e compensação/transporte
    de prejuízos acumulados entre anos.
    """
    engine = InvestmentEngine()
    engine.set_transactions([
        # Prejuízo em FII em 2024: compra 100 @ 100, vende 100 @ 90 -> prejuízo R$ 1.000
        Transaction(data="2024-01-10", ticker="HGLG11", tipo_ativo="fii", operacao="compra", quantidade=100, valor_unitario=100.0),
        Transaction(data="2024-06-15", ticker="HGLG11", tipo_ativo="fii", operacao="venda", quantidade=100, valor_unitario=90.0),
        # Compra FII em 2025 e vende com lucro de R$ 400 em 03/2025 -> compensa R$ 400, sobra R$ 600 de prejuízo
        Transaction(data="2025-01-10", ticker="HGLG11", tipo_ativo="fii", operacao="compra", quantidade=100, valor_unitario=100.0),
        Transaction(data="2025-03-20", ticker="HGLG11", tipo_ativo="fii", operacao="venda", quantidade=100, valor_unitario=104.0),
        # Ações em 2025:
        # 05/2025: venda <= 20k com lucro (isento)
        Transaction(data="2025-02-01", ticker="PETR4", tipo_ativo="ação", operacao="compra", quantidade=100, valor_unitario=30.0),
        Transaction(data="2025-05-10", ticker="PETR4", tipo_ativo="ação", operacao="venda", quantidade=100, valor_unitario=35.0),
        # 07/2025: venda > 20k com prejuízo de R$ 500 -> acumula R$ 500 para 2026
        Transaction(data="2025-06-01", ticker="VALE3", tipo_ativo="ação", operacao="compra", quantidade=500, valor_unitario=50.0),
        Transaction(data="2025-07-15", ticker="VALE3", tipo_ativo="ação", operacao="venda", quantidade=500, valor_unitario=49.0),
    ])

    snap = engine.gerar_snapshot_anual_irpf(2025)
    rv = snap["renda_variavel"]
    meses = {m["mes_ano"]: m for m in rv["meses"]}

    assert set(meses.keys()) == {"03/2025", "05/2025", "07/2025"}

    # 03/2025: FII teve lucro de 400, mas compensou com prejuízo de 1000 de 2024 -> DARF = 0
    assert meses["03/2025"]["resultado_fiis"] == 400.0
    assert meses["03/2025"]["darf_fiis"] == 0.0

    # 05/2025: Ações venda 3.500 (<= 20k) com lucro 500 -> isento
    assert meses["05/2025"]["vendas_acoes"] == 3500.0
    assert meses["05/2025"]["resultado_acoes"] == 500.0
    assert meses["05/2025"]["lucro_isento_acoes"] == 500.0
    assert meses["05/2025"]["darf_acoes"] == 0.0

    # 07/2025: Ações venda 24.500 (> 20k) com prejuízo -500
    assert meses["07/2025"]["vendas_acoes"] == 24500.0
    assert meses["07/2025"]["resultado_acoes"] == -500.0
    assert meses["07/2025"]["lucro_isento_acoes"] == 0.0
    assert meses["07/2025"]["darf_acoes"] == 0.0

    # Prejuízo acumulado transportado em 31/12/2025
    assert rv["prejuizo_acumulado_final"]["fii"] == 600.0
    assert rv["prejuizo_acumulado_final"]["acao"] == 500.0


def test_tool_gerar_guia_irpf_com_proventos_mockados():
    """Valida a ferramenta gerar_guia_irpf com dados e proventos mockados (offline)."""
    ctx = InvestContext(excel_path="nao_existe.xlsx")
    ctx.engine.set_transactions([
        Transaction(data="2024-06-10", ticker="MXRF11", tipo_ativo="fii", operacao="compra", quantidade=100, valor_unitario=10.0),
        Transaction(data="2025-02-10", ticker="MXRF11", tipo_ativo="fii", operacao="compra", quantidade=60, valor_unitario=9.22),
        Transaction(data="2025-03-05", ticker="PETR4", tipo_ativo="ação", operacao="compra", quantidade=50, valor_unitario=35.0),
        Transaction(data="2025-08-15", ticker="PETR4", tipo_ativo="ação", operacao="venda", quantidade=50, valor_unitario=38.0),
    ])
    ctx._carteira_carregada = True
    ctx.definir_dados_proventos({
        "MXRF11": [
            {"data": "15/05/2025", "mes_ano": "05/2025", "amount": 0.10, "timestamp": int(datetime(2025, 5, 15).timestamp()), "dt": datetime(2025, 5, 15)},
            {"data": "15/01/2026", "mes_ano": "01/2026", "amount": 0.10, "timestamp": int(datetime(2026, 1, 15).timestamp()), "dt": datetime(2026, 1, 15)},
        ],
        "PETR4": [
            {"data": "20/06/2025", "mes_ano": "06/2025", "amount": 1.00, "timestamp": int(datetime(2025, 6, 20).timestamp()), "dt": datetime(2025, 6, 20)},
        ],
    })

    run_ctx = MagicMock()
    run_ctx.deps = ctx

    relatorio = gerar_guia_irpf(run_ctx, 2025)

    assert "ANO-CALENDÁRIO 2025" in relatorio
    assert "1. FICHA BENS E DIREITOS" in relatorio
    assert "07 - Fundos" in relatorio
    assert "03 - Fundos de Investimento Imobiliário (FII)" in relatorio
    assert "160 cotas do Fundo Imobiliário MXRF11" in relatorio
    assert "2. FICHA RENDIMENTOS ISENTOS E NÃO TRIBUTÁVEIS (2025)" in relatorio
    assert "Dividendos de Ações" in relatorio
    assert "PETR4: R$ 50,00" in relatorio
    assert "Rendimentos de FIIs" in relatorio
    assert "MXRF11: R$ 16,00" in relatorio
    assert "3. ABA RENDA VARIÁVEL (2025)" in relatorio
    assert "08/2025:" in relatorio
    assert "ISENTO" in relatorio
    # Garante que provento de 2026 não vazou para 2025 (160 * 0.10 = 16,00 e não 32,00)
    assert "MXRF11: R$ 32,00" not in relatorio


def test_tool_gerar_guia_irpf_offline_sem_proventos():
    """Garante que gerar_guia_irpf não quebra se a consulta de proventos falhar offline."""
    ctx = InvestContext(excel_path="nao_existe.xlsx")
    ctx.engine.set_transactions([
        Transaction(data="2025-01-10", ticker="VALE3", tipo_ativo="ação", operacao="compra", quantidade=10, valor_unitario=60.0),
    ])
    ctx._carteira_carregada = True
    ctx.obter_proventos_historicos = MagicMock(side_effect=RuntimeError("Sem internet"))

    run_ctx = MagicMock()
    run_ctx.deps = ctx

    relatorio = gerar_guia_irpf(run_ctx, 2025)
    assert "VALE3" in relatorio
    assert "Nenhum provento registrado ou disponível para 2025" in relatorio


def test_assistant_agent_irpf_com_test_model():
    """Valida que o assistant_agent possui e aciona a ferramenta gerar_guia_irpf via TestModel."""
    ctx = InvestContext(excel_path="nao_existe.xlsx")
    ctx.engine.set_transactions([
        Transaction(data="2025-01-10", ticker="MXRF11", tipo_ativo="fii", operacao="compra", quantidade=100, valor_unitario=10.0),
    ])
    ctx._carteira_carregada = True
    ctx.definir_dados_proventos({})

    test_model = TestModel()
    agent = criar_agente_assistente(model=test_model)

    res = agent.run_sync(
        "Monte meu guia de declaração de IRPF de 2025",
        deps=ctx,
    )

    assert res.output is not None
    assert "gerar_guia_irpf" in test_model.last_model_request_parameters.function_tools[0].name or any(
        t.name == "gerar_guia_irpf"
        for t in test_model.last_model_request_parameters.function_tools
    )


def test_gerar_conteudo_guia_irpf_texto_completo():
    """Valida cabeçalho com data de geração e todas as seções via irpf_exporter."""
    ctx = InvestContext(excel_path="nao_existe.xlsx")
    ctx.engine.set_transactions([
        Transaction(data="2024-05-10", ticker="MXRF11", tipo_ativo="fii", operacao="compra", quantidade=100, valor_unitario=10.0),
        Transaction(data="2025-03-01", ticker="PETR4", tipo_ativo="ação", operacao="compra", quantidade=100, valor_unitario=30.0),
        Transaction(data="2025-09-10", ticker="PETR4", tipo_ativo="ação", operacao="venda", quantidade=100, valor_unitario=35.0),
    ])
    ctx._carteira_carregada = True
    ctx.definir_dados_proventos({
        "MXRF11": [
            {"data": "15/06/2025", "mes_ano": "06/2025", "amount": 0.12, "timestamp": int(datetime(2025, 6, 15).timestamp()), "dt": datetime(2025, 6, 15)},
        ],
        "PETR4": [
            {"data": "20/07/2025", "mes_ano": "07/2025", "amount": 1.50, "timestamp": int(datetime(2025, 7, 20).timestamp()), "dt": datetime(2025, 7, 20)},
        ],
    })

    conteudo = gerar_conteudo_guia_irpf_texto(ctx, 2025)

    assert "GUIA DE DECLARAÇÃO ANUAL DE IRPF — ANO-CALENDÁRIO 2025" in conteudo
    assert "Gerado em:" in conteudo
    assert "1. FICHA BENS E DIREITOS" in conteudo
    assert "Situação em 31/12/2024: R$ 1.000,00" in conteudo
    assert "Situação em 31/12/2025: R$ 1.000,00" in conteudo
    assert "Discriminação: 100 cotas do Fundo Imobiliário MXRF11" in conteudo
    assert "2. FICHA RENDIMENTOS ISENTOS E NÃO TRIBUTÁVEIS (2025)" in conteudo
    assert "Dividendos de Ações" in conteudo
    assert "PETR4: R$ 150,00" in conteudo
    assert "Rendimentos de FIIs" in conteudo
    assert "MXRF11: R$ 12,00" in conteudo
    assert "3. ABA RENDA VARIÁVEL (2025)" in conteudo
    assert "09/2025:" in conteudo
    assert "ISENTO" in conteudo
    assert "Saldo de Prejuízo Acumulado a Compensar em 31/12/2025 (transportar para 2026):" in conteudo


def test_exportar_guia_irpf_txt_grava_utf8(tmp_path):
    """Valida a gravação em arquivo .txt UTF-8 e o retorno do caminho salvo."""
    ctx = InvestContext(excel_path="nao_existe.xlsx")
    ctx.engine.set_transactions([
        Transaction(data="2025-01-15", ticker="ITSA4", tipo_ativo="ação", operacao="compra", quantidade=200, valor_unitario=10.0),
    ])
    ctx._carteira_carregada = True
    ctx.definir_dados_proventos({})

    destino = tmp_path / "export" / "guia_irpf_2025.txt"
    salvo = exportar_guia_irpf_txt(ctx, 2025, str(destino))

    assert salvo == str(destino)
    assert destino.exists()

    texto_lido = destino.read_text(encoding="utf-8")
    assert "GUIA DE DECLARAÇÃO ANUAL DE IRPF — ANO-CALENDÁRIO 2025" in texto_lido
    assert "200 ações de ITSA4" in texto_lido
    assert "03 - Participações Societárias" in texto_lido


def test_exportar_guia_irpf_txt_offline_sem_proventos(tmp_path):
    """Garante que exportar_guia_irpf_txt trata falha de proventos offline graciosamente."""
    ctx = InvestContext(excel_path="nao_existe.xlsx")
    ctx.engine.set_transactions([
        Transaction(data="2025-02-10", ticker="HGLG11", tipo_ativo="fii", operacao="compra", quantidade=10, valor_unitario=160.0),
    ])
    ctx._carteira_carregada = True
    ctx.obter_proventos_historicos = MagicMock(side_effect=ConnectionError("Offline"))

    destino = tmp_path / "guia_offline.txt"
    salvo = exportar_guia_irpf_txt(ctx, 2025, str(destino))

    assert salvo == str(destino)
    texto_lido = destino.read_text(encoding="utf-8")
    assert "HGLG11" in texto_lido
    assert "Nenhum provento registrado ou disponível para 2025" in texto_lido


def test_guia_irpf_separa_dividendos_codigo_09_fiis_codigo_26_e_jcp_codigo_10():
    """
    Valida que o Guia Anual de IRPF separa corretamente:
    - Dividendos de ações no Código 09 (Rendimentos Isentos)
    - Rendimentos de FIIs no Código 26 (Rendimentos Isentos)
    - JCP no Código 10 (Tributação Exclusiva/Definitiva) pelo valor líquido (R$ 0,17 para bruto R$ 0,20).
    """
    ctx = InvestContext(excel_path="nao_existe.xlsx")
    ctx.engine.set_transactions([
        Transaction(data="2025-01-10", ticker="PETR4", tipo_ativo="ação", operacao="compra", quantidade=10, valor_unitario=35.0),
        Transaction(data="2025-01-10", ticker="MXRF11", tipo_ativo="fii", operacao="compra", quantidade=100, valor_unitario=10.0),
        Transaction(data="2025-01-10", ticker="ITUB4", tipo_ativo="ação", operacao="compra", quantidade=1, valor_unitario=32.0),
    ])
    ctx._carteira_carregada = True
    ctx.definir_dados_proventos({
        "PETR4": [
            {
                "data": "20/06/2025",
                "mes_ano": "06/2025",
                "amount": 1.00,
                "tipo_provento": "dividendo",
                "timestamp": int(datetime(2025, 6, 20).timestamp()),
                "dt": datetime(2025, 6, 20),
            }
        ],
        "MXRF11": [
            {
                "data": "15/06/2025",
                "mes_ano": "06/2025",
                "amount": 0.12,
                "tipo_provento": "rendimento",
                "timestamp": int(datetime(2025, 6, 15).timestamp()),
                "dt": datetime(2025, 6, 15),
            }
        ],
        "ITUB4": [
            {
                "data": "01/12/2025",
                "mes_ano": "12/2025",
                "amount": 0.20,
                "tipo_provento": "jcp",
                "cnpj_fonte": "60.872.504/0001-23",
                "empresa_fonte": "ITAU UNIBANCO HOLDING S.A.",
                "timestamp": int(datetime(2025, 12, 1).timestamp()),
                "dt": datetime(2025, 12, 1),
            }
        ],
    })

    conteudo = gerar_conteudo_guia_irpf_texto(ctx, 2025)

    secao_isentos = conteudo.split("2. FICHA RENDIMENTOS ISENTOS E NÃO TRIBUTÁVEIS (2025)")[1].split(
        "2.1. FICHA RENDIMENTOS SUJEITOS À TRIBUTAÇÃO EXCLUSIVA/DEFINITIVA (2025)"
    )[0]
    secao_exclusivos = conteudo.split(
        "2.1. FICHA RENDIMENTOS SUJEITOS À TRIBUTAÇÃO EXCLUSIVA/DEFINITIVA (2025)"
    )[1].split("3. ABA RENDA VARIÁVEL (2025)")[0]

    # Isentos: PETR4 (Código 09) e MXRF11 (Código 26), sem misturar ITUB4
    assert "Código 09" in secao_isentos
    assert "PETR4: R$ 10,00" in secao_isentos
    assert "Código 26" in secao_isentos
    assert "MXRF11: R$ 12,00" in secao_isentos
    assert "ITUB4" not in secao_isentos

    # Exclusiva/Definitiva: ITUB4 (Código 10) com líquido R$ 0,17, bruto R$ 0,20 e IRRF R$ 0,03
    assert "Código 10" in secao_exclusivos
    assert "Total Líquido: R$ 0,17" in secao_exclusivos
    assert "ITUB4 (ITAU UNIBANCO HOLDING S.A. - CNPJ 60.872.504/0001-23): R$ 0,17" in secao_exclusivos
    assert "Bruto: R$ 0,20 | IRRF 15% retido na fonte: R$ 0,03" in secao_exclusivos


def test_guia_irpf_respeita_data_com_e_data_pagamento_na_virada_de_ano():
    """
    Valida que provento com Data Com em 12/2025 e Data Pagamento em 01/2026
    (com venda total na Data Ex em 12/2025) entra apenas no IRPF de 2026, e não em 2025.
    """
    ctx = InvestContext(excel_path="nao_existe.xlsx")
    ctx.engine.set_transactions([
        Transaction(data="05/12/2025", ticker="ITSA4", tipo_ativo="ação", operacao="compra", quantidade=100, valor_unitario=10.0),
        Transaction(data="22/12/2025", ticker="ITSA4", tipo_ativo="ação", operacao="venda", quantidade=100, valor_unitario=11.0),
    ])
    ctx._carteira_carregada = True
    ctx.definir_dados_proventos({
        "ITSA4": [
            {
                "ticker": "ITSA4",
                "data_com": "19/12/2025",
                "data_pagamento": "08/01/2026",
                "valor_bruto": 0.50,
                "tipo_provento": "dividendo",
            }
        ]
    })

    guia_2025 = gerar_conteudo_guia_irpf_texto(ctx, 2025)
    assert "Nenhum provento registrado ou disponível para 2025" in guia_2025
    assert "ITSA4: R$ 50,00" not in guia_2025

    guia_2026 = gerar_conteudo_guia_irpf_texto(ctx, 2026)
    assert "2. FICHA RENDIMENTOS ISENTOS E NÃO TRIBUTÁVEIS (2026)" in guia_2026
    assert "ITSA4: R$ 50,00" in guia_2026
