import os
import sys
import re
import json
import requests
from datetime import datetime

# ==============================================================================
# CONFIGURAÇÕES DE AMBIENTE (SECRETS DO GITHUB)
# ==============================================================================
URL_API_IOMAT = os.environ.get("API_IOMAT_URL", "https://api.iomat.mt.gov.br")
URL_WEBHOOK_PLANILHA = os.environ.get("WEBHOOK_ATOS_DOE_URL")

# Datas para parâmetros da API e registro de dados
DATA_HOJE_ISO = datetime.now().strftime("%Y-%m-%d")
DATA_HOJE_BR = datetime.now().strftime("%d/%m/%Y")

# ==============================================================================
# 1. MOTOR DE FILTRAGEM RIGOROSA (ELIMINA PESSOAL, LICITAÇÕES E NÃO-TÉCNICOS)
# ==============================================================================
def eh_ato_educacao_profissional(texto_materia):
    """
    Retorna True se for um ato regulatório do CEE-MT sobre Educação Técnica.
    Descarta sumariamente diárias, exonerações, licitações e ensino fundamental.
    """
    if not texto_materia or not isinstance(texto_materia, str):
        return False

    texto = texto_materia.upper()

    # 1.1 Filtro Negativo com limites de palavra para não colidir com 'INTERMEDIÁRIAS'
    termos_descarte = [
        r'\bNOMEAR\b', r'\bEXONERAR\b', r'\bLICENÇA\b', r'\bFÉRIAS\b', r'\bPREGÃO\b', 
        r'CONTRATO\s+N[º°.]', r'DISPENSA\s+DE\s+LICITAÇÃO', r'\bAPOSENTADORIA\b', 
        r'PROGRESSÃO\s+FUNCIONAL', r'ESTÁGIO\s+PROBATÓRIO', r'\bDIÁRIAS?\b', 
        r'\bLOCAÇÃO\b', r'PRESTAÇÃO\s+DE\s+CONTAS', r'EXTRATO\s+DE\s+TERMO\s+ADITIVO', 
        r'ATA\s+DE\s+REGISTRO\s+DE\s+PREÇOS'
    ]
    for td in termos_descarte:
        if re.search(td, texto):
            return False

    # 1.2 Filtro Negativo de Ensino Não-Profissionalizante
    if any(inf in texto for inf in ["EDUCAÇÃO INFANTIL", "ENSINO FUNDAMENTAL", "CRECHE"]):
        if "TÉCNICO" not in texto and "PROFISSIONAL" not in texto and "ESPECIALIZAÇÃO" not in texto:
            return False

    # 1.3 Filtro Positivo de Órgão Regulador Estadual
    tem_orgao = any(org in texto for org in [
        "CONSELHO ESTADUAL DE EDUCAÇÃO", "CEE/MT", "CEE-MT", "PRESIDÊNCIA DO CEE"
    ])

    # 1.4 Filtro Positivo Obrigatório: Educação Técnica Profissional
    tem_educacao_tecnica = any(term in texto for term in [
        "EDUCAÇÃO PROFISSIONAL", "CURSO TÉCNICO", "TÉCNICO EM", "HABILITAÇÃO TÉCNICA",
        "RECONHECIMENTO DE CURSO TÉCNICO", "CREDENCIAMENTO", "TURMAS ESPECIAIS",
        "ESPECIALIZAÇÃO TÉCNICA", "CONVALIDAÇÃO DE ESTUDOS", "CONVALIDAR"
    ])

    return tem_orgao and tem_educacao_tecnica

# ==============================================================================
# 2. PARSER SEMÂNTICO BASEADO NAS 12 TIPOLOGIAS OFICIAIS E CASOS REAIS
# ==============================================================================
def extrair_metadados_doe(materia_json):
    if not isinstance(materia_json, dict):
        return None

    texto = materia_json.get("conteudo") or materia_json.get("texto") or materia_json.get("descricao") or ""
    texto = re.sub(r'\s+', ' ', str(texto)).strip()
    if not texto:
        return None

    texto_up = texto.upper()
    
    pagina = materia_json.get("pagina") or materia_json.get("numero_pagina") or "DOE-MT"
    data_pub = materia_json.get("data_publicacao") or DATA_HOJE_BR

    # 2.1 Identificação do Número Oficial do Ato (Ex: ATO 312/2025-CEE/MT)
    m_ato = re.search(r'ATO:?\s*(\d+/\d{4})\s*[-–]\s*CEE/MT', texto, flags=re.IGNORECASE)
    num_ato = f"Ato {m_ato.group(1)}-CEE/MT" if m_ato else "Ato CEE/MT"

    # 2.2 Identificação de Processo e Parecer Técnico
    m_proc = re.search(r'Processos?\s*(?:N[º°.]?\s*)?([0-9][0-9/A-Z.-]*)', texto, flags=re.IGNORECASE)
    m_parecer = re.search(r'Parecer(?:es)?\s*(?:CEPS\s*)?(?:N[º°.]?\s*)?([0-9/]+)', texto, flags=re.IGNORECASE)
    
    processo = m_proc.group(1).rstrip('.,- ') if m_proc else ""
    if processo.endswith('/MTe'):
        processo = processo[:-1]

    parecer = m_parecer.group(1).rstrip('.,- ') if m_parecer else ""

    # 2.3 Identificação da Instituição de Ensino
    m_inst = re.search(r'INTERESSAD[OA]\s*(?:\\([A-Z]\\))?\s*:\s*([^,]+)', texto, flags=re.IGNORECASE)
    if m_inst and m_inst.group(1):
        instituicao = re.sub(r'\s+', ' ', m_inst.group(1)).strip()
    else:
        m_inst_fallback = re.search(r'(?:ESCOLA|COL[ÉE]GIO|INSTITUTO|CENTRO|FACULDADE|ETEC|COMPLEXO)\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s\.\-0-9]+?)(?=\s*[,-–]|\s+localizada|\s+mantid)', texto_up)
        instituicao = re.sub(r'\s+', ' ', m_inst_fallback.group(0)).strip() if m_inst_fallback else "INSTITUIÇÃO NÃO IDENTIFICADA"

    # 2.4 Município Sede da Instituição
    m_sede = re.search(r'Munic[íi]pio\s+de\s+([A-Za-zÀ-ÿ\s]+?)(?:-MT|/MT|\s*,\s*mantid|\s*[,–\-])', texto, flags=re.IGNORECASE)
    cidade_sede = re.sub(r'\s+', ' ', m_sede.group(1)).strip().upper() if m_sede else "CUIABÁ"

    # 2.5 Identificação do Nome do Curso Técnico ou Especialização
    m_esp = re.search(r'ESPECIALIZAÇÃO\s+TÉCNICA(?:\s+DE\s+N[ÍI]VEL\s+M[ÉE]DIO)?\s+(?:EM\s+)?([A-Za-zÀ-ÿ\s]+?)(?=[,;\s]*(?:[-–]|Eixo|EAD|presencial|no\s+período))', texto, flags=re.IGNORECASE)
    m_curso = re.search(r'Curso\s+d[eoa]\s+Educação\s+Profissional\s+Técnica\s+de\s+Nível\s+Médio(?:,\s*|\s+)em\s+([A-Za-zÀ-ÿ\s]+?)(?=[,;\s]*(?:[-–]|Eixo|nas\s+formas|presencial|Turma|ofertado|no\s+período))', texto, flags=re.IGNORECASE)
    
    if m_esp:
        c_nome = re.sub(r'\s+', ' ', m_esp.group(1)).strip().upper()
        nome_curso = f"ESPECIALIZAÇÃO TÉCNICA EM {c_nome}"
    elif m_curso:
        c_nome = re.sub(r'\s+', ' ', m_curso.group(1)).strip().upper()
        nome_curso = f"TÉCNICO EM {c_nome}"
    else:
        m_tec = re.search(r'T[ÉE]CNICO\s+EM\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s]+?)(?=\s*[,.;\n\r]|\s+NA\s+FORMA|\s+MODALIDADE|\s+COM|\s+EIXO|\s+SUBSEQUENTE)', texto_up)
        c_nome = re.sub(r'\s+', ' ', m_tec.group(1)).strip() if m_tec else ""
        nome_curso = f"TÉCNICO EM {c_nome}" if c_nome else "CURSO TÉCNICO"

    # 2.6 Detecção das 12 Tipologias e Modalidades Regulatórias
    is_fora_sede = any(fs in texto_up for fs in ["FORA DE SEDE", "DESCENTRALIZAD", "POLO", "EXTENSÃO NO MUNICÍPIO"])
    is_convalidacao = any(cv in texto_up for cv in ["CONVALIDAR", "CONVALIDAÇÃO", "CONVALIDAÇÃO DE ESTUDOS"])
    is_turma_especial = any(te in texto_up for te in ["TURMAS ESPECIAIS", "TURMA ESPECIAL", "TURMA ÚNICA", "TURMA UNICA"])
    is_renovacao = any(rn in texto_up for rn in ["RENOVAÇÃO DE RECONHECIMENTO", "RENOVAÇÃO DE AUTORIZAÇÃO", "RENOVAÇÃO DO CREDENCIAMENTO"]) and not is_convalidacao
    is_ead = "EAD" in texto_up or "A DISTÂNCIA" in texto_up

    # 2.7 Mapeamento Preciso da Cidade do Curso (Fora de Sede)
    cidade_curso = cidade_sede
    if is_fora_sede:
        m_polo = re.search(r'(?:fora\s+de\s+sede[^\n]*?no\s+[Mm]unic[íi]pio\s+de|ofertado\s+fora\s+de\s+sede,\s*no\s+[Mm]unic[íi]pio\s+de|polo\s+(?:em|no|de)?)\s+([A-Za-zÀ-ÿ\s]+?)(?:-MT|/MT|\s*[,–.]|\s*-\s*)', texto, flags=re.IGNORECASE)
        if m_polo:
            cidade_candidata = re.sub(r'\s+', ' ', m_polo.group(1)).strip().upper()
            if len(cidade_candidata) > 2 and cidade_candidata != cidade_sede:
                cidade_curso = cidade_candidata

    # 2.8 Enquadramento do Tipo de Ato (12 Tipologias Oficiais)
    if is_convalidacao:
        if is_fora_sede:
            tipo_ato = "AUTORIZAÇÃO FORA DE SEDE - CONVALIDAÇÃO DE ESTUDOS"
        elif is_turma_especial:
            tipo_ato = "AUTORIZAÇÃO PARA TURMAS ESPECIAIS - CONVALIDAÇÃO DE ESTUDOS"
        else:
            tipo_ato = "AUTORIZAÇÃO ED. PROFISSIONAL - CONVALIDAÇÃO DE ESTUDOS"
        tipo_acao = "INSERIR_NOVO_FORA_DE_SEDE" if is_fora_sede else "INSERIR_NOVO_SEDE"

    elif is_renovacao:
        tipo_ato = "RENOVAÇÃO DE RECONHECIMENTO"
        tipo_acao = "ATUALIZAR_RENOVACAO"

    elif is_turma_especial:
        tipo_ato = "AUTORIZAÇÃO PARA TURMAS ESPECIAIS"
        tipo_acao = "INSERIR_NOVO_FORA_DE_SEDE" if is_fora_sede else "INSERIR_NOVO_SEDE"

    elif is_fora_sede:
        tipo_ato = "AUTORIZAÇÃO FORA DE SEDE"
        tipo_acao = "INSERIR_NOVO_FORA_DE_SEDE"

    elif is_ead:
        tipo_ato = "AUTORIZAÇÃO / ESPECIALIZAÇÃO TÉCNICA EAD"
        tipo_acao = "INSERIR_NOVO_SEDE"

    else:
        if "CONCOMITANTE E SUBSEQUENTE" in texto_up:
            tipo_ato = "AUTORIZAÇÃO ED. PROFISSIONAL CONCOMITANTE E SUBSEQUENTE"
        elif "SUBSEQUENTE" in texto_up:
            tipo_ato = "AUTORIZAÇÃO ED. PROFISSIONAL SUBSEQUENTE"
        elif "CONCOMITANTE" in texto_up:
            tipo_ato = "AUTORIZAÇÃO ED. PROFISSIONAL CONCOMITANTE"
        elif "INTEGRADO" in texto_up:
            tipo_ato = "AUTORIZAÇÃO ED. PROFISSIONAL INTEGRADO"
        else:
            tipo_ato = "AUTORIZAÇÃO ED. PROFISSIONAL"
        tipo_acao = "INSERIR_NOVO_SEDE"

    # 2.9 Extração de Vigência / Período
    m_datas = re.search(r'período\s+de\s+(\d{2}/\d{2}/\d{4})\s+a\s+(\d{2}/\d{2}/\d{4})', texto, flags=re.IGNORECASE)
    if m_datas:
        validade = f"{m_datas.group(1)} a {m_datas.group(2)}"
    else:
        m_prazo = re.search(r'PRAZO\s+DE\s+(\d+)\s+ANOS', texto_up)
        anos = int(m_prazo.group(1)) if m_prazo else 4
        try:
            ano_atual = int(data_pub.split("/")[-1])
        except Exception:
            ano_atual = datetime.now().year
        validade = f"{data_pub} a {data_pub[:6]}{ano_atual + anos}"

    return {
        "acao": tipo_acao,
        "instituicao": instituicao,
        "curso": nome_curso,
        "cidade_sede": cidade_sede,
        "municipio_curso": cidade_curso,
        "tipo_ato": tipo_ato,
        "documento": num_ato,
        "processo": processo,
        "parecer": parecer,
        "validade": validade,
        "data_publicacao": data_pub,
        "pagina": str(pagina),
        "situacao": "REGULAR"
    }

# ==============================================================================
# 3. EXTRAÇÃO VIA API DO IOMAT E DISPARO AO GOOGLE SHEETS
# ==============================================================================
def varredura_api_iomat():
    print(f"🚀 Iniciando varredura via API do IOMAT ({URL_API_IOMAT}) para {DATA_HOJE_BR}...", flush=True)

    endpoint = f"{URL_API_IOMAT}/v1/materias"
    params = {
        "data": DATA_HOJE_ISO,
        "termo": "Educação Profissional"
    }
    headers = {
        "Accept": "application/json",
        "User-Agent": "RadarEducacaoProfissionalMT/1.0"
    }

    atos_validados = []

    try:
        r = requests.get(endpoint, params=params, headers=headers, timeout=30)
        if r.status_code == 200:
            dados_api = r.json()
            materias = dados_api if isinstance(dados_api, list) else dados_api.get("itens") or dados_api.get("data") or dados_api.get("materias") or []
            
            for mat in materias:
                conteudo = mat.get("conteudo") or mat.get("texto") or mat.get("descricao") or ""
                if eh_ato_educacao_profissional(conteudo):
                    metadados = extrair_metadados_doe(mat)
                    if metadados:
                        atos_validados.append(metadados)
        else:
            print(f"ℹ️ API retornou status HTTP {r.status_code}. Edição ainda não publicada ou sem matérias.", flush=True)
    except Exception as e:
        print(f"⚠️ Erro ao consultar a API do IOMAT: {e}", flush=True)

    print(f"🔍 Atos de Educação Profissional Técnica identificados: {len(atos_validados)}", flush=True)

    # Envio para o Webhook da Planilha Google
    if atos_validados and URL_WEBHOOK_PLANILHA:
        print(f"📡 Enviando {len(atos_validados)} ato(s) estruturado(s) para a Planilha Google...", flush=True)
        try:
            resp = requests.post(URL_WEBHOOK_PLANILHA, json={"atos": atos_validados}, timeout=45)
            print(f"⭐ Resposta do Google Sheets: {resp.text}", flush=True)
        except Exception as err:
            print(f"❌ Falha no envio para a Planilha: {err}", flush=True)

if __name__ == "__main__":
    varredura_api_iomat()
