from datetime import datetime
import json
import os
import re
import sys
import requests

# ==============================================================================
# CONFIGURAÇÃO DE AMBIENTE
# ==============================================================================
URL_API_IOMAT = os.environ.get(
    "API_IOMAT_URL", "https://api.iomat.mt.gov.br"
)  # Endpoint base da API
URL_WEBHOOK_PLANILHA = os.environ.get("WEBHOOK_ATOS_DOE_URL")

# Formato de data comum em APIs (AAAA-MM-DD) e para exibição (DD/MM/AAAA)
hoje_iso = datetime.now().strftime("%Y-%m-%d")
hoje_br = datetime.now().strftime("%d/%m/%Y")


# ==============================================================================
# 1. FILTRAGEM SEMÂNTICA DIRETA NO TEXTO DA MATÉRIA
# ==============================================================================
def eh_ato_educacao_profissional(texto_materia):
  texto = texto_materia.upper()

  # Descarta pessoal e licitações
  termos_proibidos = [
      "NOMEAR",
      "EXONERAR",
      "LICENÇA",
      "FÉRIAS",
      "PREGÃO",
      "CONTRATO Nº",
      "DISPENSA DE LICITAÇÃO",
      "APOSENTADORIA",
      "PROGRESSÃO FUNCIONAL",
  ]
  if any(tp in texto for tp in termos_proibidos):
    return False

  # Descarta ensino infantil e fundamental
  if (
      "EDUCAÇÃO INFANTIL" in texto or "ENSINO FUNDAMENTAL" in texto
  ) and "TÉCNICO" not in texto:
    return False

  # Exige órgão regulador e educação técnica
  tem_orgao = any(
      org in texto
      for org in ["CONSELHO ESTADUAL DE EDUCAÇÃO", "CEE/MT", "CEE-MT"]
  )
  tem_tecnico = any(
      term in texto
      for term in [
          "EDUCAÇÃO PROFISSIONAL",
          "CURSO TÉCNICO",
          "TÉCNICO EM",
          "HABILITAÇÃO TÉCNICA",
      ]
  )

  return tem_orgao and tem_tecnico


# ==============================================================================
# 2. PARSER DAS 3 REGRAS DE NEGÓCIO (RENOVAÇÃO, SEDE, FORA DE SEDE)
# ==============================================================================
def extrair_metadados(materia_json):
  # O corpo do texto pode vir em campos como 'conteudo', 'texto', 'descricao' ou 'materia'
  texto = (
      materia_json.get("conteudo")
      or materia_json.get("texto")
      or materia_json.get("descricao")
      or ""
  )
  pagina = (
      materia_json.get("pagina")
      or materia_json.get("numero_pagina")
      or "DOE-MT"
  )
  data_pub = materia_json.get("data_publicacao") or hoje_br

  texto_up = texto.upper()

  # A. Nome da Instituição
  m_inst = re.search(
      r"(?:ESCOLA|COL[ÉE]GIO|INSTITUTO|CENTRO|FACULDADE|ETEC|COMPLEXO)\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s\.\-0-9]+?)(?=\s*[,-–]|\s+MANTID|\s+LOCALIZAD|\s+SITUA|\s+COM\s+SEDE)",
      texto_up,
  )
  if m_inst:
    nome_instituicao = m_inst.group(0).strip()
  else:
    m_mant = re.search(
        r"MANTID[AO]\s+POR\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s\.\-0-9]+?)(?=\s*[,-–.]|\s+COM\s+SEDE)",
        texto_up,
    )
    nome_instituicao = (
        m_mant.group(1).strip()
        if m_mant
        else materia_json.get("orgao", "INSTITUIÇÃO NÃO IDENTIFICADA")
    )

  # B. Curso Técnico
  m_curso = re.search(
      r"T[ÉE]CNICO\s+EM\s+([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s]+?)(?=\s*[,.;\n\r]|\s+NA\s+FORMA|\s+MODALIDADE|\s+COM|\s+EIXO|\s+SUBSEQUENTE)",
      texto_up,
  )
  nome_curso = (
      f"TÉCNICO EM {m_curso.group(1).strip()}"
      if m_curso
      else "CURSO TÉCNICO GERAL"
  )

  # C. Município Sede da Escola
  m_sede = re.search(
      r"(?:COM\s+SEDE|LOCALIZAD[AO]|SITUAD[AO]|MUNIC[ÍI]PIO)\s+(?:EM|NO|DE)?\s*([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s]+?)(?=\s*[,-–.]|\s+MT|\s+ESTADO)",
      texto_up,
  )
  cidade_sede = m_sede.group(1).strip() if m_sede else "CUIABÁ"

  # D. Classificação da Regra de Negócio
  is_renovacao = any(
      r in texto_up
      for r in [
          "RENOVAÇÃO DE RECONHECIMENTO",
          "RENOVAÇÃO DE AUTORIZAÇÃO",
          "RENOVAÇÃO DO CREDENCIAMENTO",
      ]
  )
  is_fora_de_sede = any(
      fs in texto_up
      for fs in [
          "FORA DE SEDE",
          "DESCENTRALIZAD",
          "CLASSE DESCENTRALIZADA",
          "EXTENSÃO NO MUNICÍPIO",
          "POLO",
      ]
  )

  if is_renovacao:
    tipo_acao = "ATUALIZAR_RENOVACAO"
    tipo_ato = "RENOVAÇÃO DE RECONHECIMENTO"
    cidade_curso = cidade_sede
  elif is_fora_de_sede:
    tipo_acao = "INSERIR_NOVO_FORA_DE_SEDE"
    tipo_ato = "AUTORIZAÇÃO FORA DE SEDE"
    # Extrai especificamente a cidade onde a turma descentralizada/polo vai rodar
    m_polo = re.search(
        r"(?:FORA\s+DE\s+SEDE|DESCENTRALIZAD[AO]|POLO|MUNIC[ÍI]PIO)\s+(?:EM|DE|NO)?\s*([A-ZÁÉÍÓÚÂÊÔÃÕÇ\s]+?)(?=\s*[,-–.]|\s+MT|\s+ESTADO)",
        texto_up,
    )
    cidade_curso = m_polo.group(1).strip() if m_polo else cidade_sede
  else:
    tipo_acao = "INSERIR_NOVO_SEDE"
    tipo_ato = "AUTORIZAÇÃO" if "AUTORIZA" in texto_up else "CREDENCIAMENTO"
    cidade_curso = cidade_sede

  # E. Documento Regulatório
  m_doc = re.search(
      r"(RESOLU[ÇC][ÃA]O|PORTARIA|PARECER)\s*(?:N[º°.]?)?\s*(\d+/\d{4}(?:-[A-Z/]+)?)",
      texto_up,
  )
  num_documento = (
      f"{m_doc.group(1).title()} {m_doc.group(2)}"
      if m_doc
      else "Ato Oficial CEE-MT"
  )

  # F. Validade
  m_prazo = re.search(r"PRAZO\s+DE\s+(\d+)\s+ANOS", texto_up)
  anos = int(m_prazo.group(1)) if m_prazo else 4
  ano_atual = int(data_pub.split("/")[-1])
  validade = f"{data_pub} a {data_pub[:6]}{ano_atual + anos}"

  return {
      "acao": tipo_acao,
      "instituicao": nome_instituicao,
      "curso": nome_curso,
      "cidade_sede": cidade_sede,
      "municipio_curso": cidade_curso,
      "tipo_ato": tipo_ato,
      "documento": num_documento,
      "validade": validade,
      "data_publicacao": data_pub,
      "pagina": str(pagina),
      "situacao": "REGULAR",
  }


# ==============================================================================
# 3. CONSUMO DA API DO IOMAT E ENVIO PARA A PLANILHA
# ==============================================================================
def varredura_api_iomat():
  print(
      f"🚀 Consultando API do IOMAT ({URL_API_IOMAT}) para {hoje_br}...",
      flush=True,
  )

  # Endpoint padrão de busca/matérias da API
  endpoint = f"{URL_API_IOMAT}/v1/materias"
  params = {"data": hoje_iso, "termo": "Educação Profissional"}

  atos_validados = []

  try:
    # Cabeçalho padrão aceitando JSON
    headers = {
        "Accept": "application/json",
        "User-Agent": "RoboEducacaoProfissionalMT/1.0",
    }
    r = requests.get(endpoint, params=params, headers=headers, timeout=30)

    if r.status_code == 200:
      dados_api = r.json()
      # Normaliza caso a API retorne uma lista direta ou um objeto com chave 'itens' / 'data'
      materias = (
          dados_api
          if isinstance(dados_api, list)
          else dados_api.get("itens")
          or dados_api.get("data")
          or dados_api.get("materias")
          or []
      )

      for mat in materias:
        conteudo = (
            mat.get("conteudo")
            or mat.get("texto")
            or mat.get("descricao")
            or ""
        )
        if eh_ato_educacao_profissional(conteudo):
          metadados = extrair_metadados(mat)
          if metadados:
            atos_validados.append(metadados)
    else:
      print(f"ℹ️ API retornou status HTTP {r.status_code}", flush=True)

  except Exception as e:
    print(f"⚠️ Erro ao consultar a API do IOMAT: {e}", flush=True)

  print(
      f"🔍 Atos de Educação Profissional validados hoje: {len(atos_validados)}",
      flush=True,
  )

  # Dispara para o Webhook da Planilha Google se houver atos
  if atos_validados and URL_WEBHOOK_PLANILHA:
    print(
        f"📡 Enviando {len(atos_validados)} ato(s) para a Planilha Google...",
        flush=True,
    )
    try:
      resp = requests.post(
          URL_WEBHOOK_PLANILHA, json={"atos": atos_validados}, timeout=45
      )
      print(f"⭐ Resposta da Planilha: {resp.text}", flush=True)
    except Exception as err:
      print(f"❌ Falha no envio para o Webhook: {err}", flush=True)


if __name__ == "__main__":
  varredura_api_iomat()
