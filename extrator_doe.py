import os
import re
import sys
import json
import requests
from datetime import datetime
from bs4 import BeautifulSoup

# ==============================================================================
# CONFIGURAÇÃO DE AMBIENTE (SECRETS)
# ==============================================================================
URL_WEBHOOK_PLANILHA = os.environ.get("WEBHOOK_ATOS_DOE_URL")
DATA_HOJE = datetime.now().strftime("%d/%m/%Y")

# ==============================================================================
# 1. MOTOR DE FILTRAGEM RIGOROSA (ZERO FALSOS POSITIVOS)
# ==============================================================================
def eh_materia_educacao_profissional(texto_materia):
    """
    Retorna True se for um ato regulatório do CEE-MT sobre Educação Técnica.
    Descarta sumariamente atos de pessoal, licitações e ensino fundamental/infantil.
    """
    texto = texto_materia.upper()

    # 1. Filtro Negativo Rígido: Pessoal, Licitações e Contratos
    termos_descarte = [
        "NOMEAR", "EXONERAR", "LICENÇA", "FÉRIAS", "PREGÃO", "CONTRATO Nº",
        "DISPENSA DE LICITAÇÃO", "APOSENTADORIA", "PROGRESSÃO FUNCIONAL",
        "ESTÁGIO PROBATÓRIO", "DIÁRIA", "LOCAÇÃO", "PRESTAÇÃO DE CONTAS",
        "EXTRATO DE TERMO ADITIVO", "ATA DE REGISTRO DE PREÇOS"
    ]
    if any(tp in texto for tp in termos_descarte):
        return False

    # 2. Filtro Negativo: Educação Infantil e Ensino Fundamental
    if any(inf in texto for inf in ["EDUCAÇÃO INFANTIL", "ENSINO FUNDAMENTAL", "CRECHE"]):
        if "TÉCNICO" not in texto and "PROFISSIONAL" not in texto:
            return False

    # 3. Filtro Positivo de Órgão Regulador Estadual
    tem_orgao = any(org in texto for org in [
        "CONSELHO ESTADUAL DE EDUCAÇÃO", "CEE/MT", "CEE-MT", "PRESIDÊNCIA DO CEE"
    ])

    # 4. Filtro Positivo Obrigatório: Educação Técnica Profissional
    tem_educacao_tecnica = any(term in texto for term in [
        "EDUCAÇÃO PROFISSIONAL", "CURSO TÉCNICO", "TÉCNICO EM", "HABILITAÇÃO TÉCNICA",
        "RECONHECIMENTO DE CURSO TÉCNICO", "CREDENCIAMENTO DE INSTITUIÇÃO"
    ])

    return tem_orgao and tem_educacao_tecnica

# ==============================================================================
# 2. PARSER SEMÂNTICO: REGRAS DE NEGÓCIO (RENOVAÇÃO, SEDE, FORA DE SEDE)
# ==============================================================================
def extrair_dados_do_ato(texto_materia, data_publicacao, pagina):
    texto = texto_materia.strip()
    texto_up = texto.upper()

    # A. Nome da Instituição de Ensino
    m_inst = re.search(r'(?:ESCOLA|COL[ÉE]GIO|INSTITUTO|CENTRO|FACULDADE|ETEC|COMPLEXO)\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s\.\-0-9]+?)(?=\s*[,-–]|\s+MANTID|\s+LOCALIZAD|\s+SITUA|\s+COM\s+SEDE)', texto_up)
    if m_inst:
        nome_instituicao = m_inst.group(0).strip()
    else:
        m_mant = re.search(r'MANTID[AO]\s+POR\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s\.\-0-9]+?)(?=\s*[,-–.]|\s+COM\s+SEDE)', texto_up)
        nome_instituicao = m_mant.group(1).strip() if m_mant else "INSTITUIÇÃO NÃO IDENTIFICADA"

    # B. Curso Técnico
    m_curso = re.search(r'T[ÉE]CNICO\s+EM\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s]+?)(?=\s*[,.;\n\r]|\s+NA\s+FORMA|\s+MODALIDADE|\s+COM|\s+EIXO|\s+SUBSEQUENTE)', texto_up)
    nome_curso = f"TÉCNICO EM {m_curso.group(1).strip()}" if m_curso else "CURSO TÉCNICO GERAL"

    # C. Cidade da Sede da Instituição
    m_sede = re.search(r'(?:COM\s+SEDE|LOCALIZAD[AO]|SITUAD[AO]|MUNIC[ÍI]PIO)\s+(?:EM|NO|DE)?\s*([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s]+?)(?=\s*[,-–.]|\s+MT|\s+ESTADO)', texto_up)
    cidade_sede = m_sede.group(1).strip() if m_sede else "CUIABÁ"

    # D. Classificação da Regra de Negócio
    is_renovacao = any(r in texto_up for r in ["RENOVAÇÃO DE RECONHECIMENTO", "RENOVAÇÃO DE AUTORIZAÇÃO", "RENOVAÇÃO DO CREDENCIAMENTO"])
    is_fora_de_sede = any(fs in texto_up for fs in ["FORA DE SEDE", "DESCENTRALIZAD", "CLASSE DESCENTRALIZADA", "EXTENSÃO NO MUNICÍPIO", "POLO"])

    if is_renovacao:
        tipo_acao = "ATUALIZAR_RENOVACAO"
        tipo_ato_desc = "RENOVAÇÃO DE RECONHECIMENTO"
        cidade_curso = cidade_sede
    elif is_fora_de_sede:
        tipo_acao = "INSERIR_NOVO_FORA_DE_SEDE"
        tipo_ato_desc = "AUTORIZAÇÃO FORA DE SEDE"
        # Extrai a cidade polo da turma descentralizada
        m_polo = re.search(r'(?:FORA\s+DE\s+SEDE|DESCENTRALIZAD[AO]|POLO|MUNIC[ÍI]PIO)\s+(?:EM|DE|NO)?\s*([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s]+?)(?=\s*[,-–.]|\s+MT|\s+ESTADO)', texto_up)
        cidade_curso = m_polo.group(1).strip() if m_polo else cidade_sede
    else:
        tipo_acao = "INSERIR_NOVO_SEDE"
        tipo_ato_desc = "AUTORIZAÇÃO" if "AUTORIZA" in texto_up else "CREDENCIAMENTO"
        cidade_curso = cidade_sede

    # E. Documento Regulatório (Resolução, Parecer ou Portaria)
    m_doc = re.search(r'(RESOLU[ÇC][ÃA]O|PORTARIA|PARECER)\s*(?:N[º°.]?)?\s*(\d+/\d{4}(?:-[A-Z/]+)?)', texto_up)
    num_documento = f"{m_doc.group(1).title()} {m_doc.group(2)}" if m_doc else "Ato Oficial CEE-MT"

    # F. Validade e Vigência
    m_prazo = re.search(r'PRAZO\s+DE\s+(\d+)\s+ANOS', texto_up)
    anos = int(m_prazo.group(1)) if m_prazo else 4
    
    m_datas = re.search(r'(\d{2}/\d{2}/\d{4})\s*[AÀ]\s*(\d{2}/\d{2}/\d{4})', texto)
    if m_datas:
        validade = f"{m_datas.group(1)} a {m_datas.group(2)}"
    else:
        ano_atual = int(data_publicacao.split("/")[-1])
        validade = f"{data_publicacao} a {data_publicacao[:6]}{ano_atual + anos}"

    return {
        "acao": tipo_acao,
        "instituicao": nome_instituicao,
        "curso": nome_curso,
        "cidade_sede": cidade_sede,
        "municipio_curso": cidade_curso,
        "tipo_ato": tipo_ato_desc,
        "documento": num_documento,
        "validade": validade,
        "data_publicacao": data_publicacao,
        "pagina": pagina,
        "situacao": "REGULAR"
    }

# ==============================================================================
# 3. EXTRAÇÃO E DISPARO
# ==============================================================================
def processar_diario_oficial():
    print(f"🚀 Iniciando varredura regulatória do DOE-MT para o dia {DATA_HOJE}...", flush=True)

    url_iomat = f"[suspicious link removed]{DATA_HOJE}"
    materias_encontradas = []
    
    try:
        r = requests.get(url_iomat, timeout=30)
        if r.status_code == 200:
            soup = BeautifulSoup(r.text, 'html.parser')
            blocos = soup.find_all(['div', 'article', 'p'], class_=re.compile(r'materia|texto|artigo', re.I))
            
            for b in blocos:
                texto_bloco = b.get_text(" ", strip=True)
                if len(texto_bloco) > 150 and eh_materia_educacao_profissional(texto_bloco):
                    ato = extrair_dados_do_ato(texto_bloco, DATA_HOJE, pagina="DOE-MT")
                    if ato:
                        materias_encontradas.append(ato)
        else:
            print(f"ℹ️ Edição do dia {DATA_HOJE} ainda não liberada ou indisponível (HTTP {r.status_code}).", flush=True)
    except Exception as e:
        print(f"⚠️ Erro na consulta ao portal IOMAT: {e}", flush=True)

    print(f"🔍 Atos de Educação Profissional validados hoje: {len(materias_encontradas)}", flush=True)

    if materias_encontradas and URL_WEBHOOK_PLANILHA:
        print(f"📡 Enviando {len(materias_encontradas)} atos para a Planilha Google...", flush=True)
        try:
            resp = requests.post(URL_WEBHOOK_PLANILHA, json={"atos": materias_encontradas}, timeout=45)
            print(f"⭐ Resposta da Planilha: {resp.text}", flush=True)
        except Exception as err:
            print(f"❌ Falha no envio: {err}", flush=True)

if __name__ == "__main__":
    processar_diario_oficial()
