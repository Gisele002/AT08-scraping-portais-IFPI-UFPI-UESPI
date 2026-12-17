import csv
import json
import logging
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import httpx
import truststore
from bs4 import BeautifulSoup
from pydantic import BaseModel, HttpUrl, field_validator

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException

truststore.inject_into_ssl()

# --------------------------------------------------
# CONFIGURACOES
# --------------------------------------------------

PORTAIS = {
    "IFPI": "https://www.ifpi.edu.br/noticias",
    "UFPI": "https://ufpi.br/",
    "UESPI": "https://uespi.br/",
}

USER_AGENT = "ColetorIESPiaui/1.0 (atividade academica)"
TIMEOUT = 15.0
INTERVALO = 1.0
LIMITE = 5

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

logger = logging.getLogger(__name__)

SELETORES = [
    "article a[href]",
    ".views-row a[href]",
    ".noticia a[href]",
    ".noticias a[href]",
    ".item-noticia a[href]",
    ".tile a[href]",
    "h2 a[href]",
    "h3 a[href]",
    "a[href*='noticia']",
    "a[href*='edital']",
    "a[href*='comunicado']",
    "a[href*='processo-seletivo']",
]


# --------------------------------------------------
# MODELO PYDANTIC
# --------------------------------------------------

class PublicacaoIES(BaseModel):
    instituicao: str
    titulo: str
    url: HttpUrl
    resumo: Optional[str] = None
    data: Optional[str] = None

    @field_validator("instituicao", "titulo", "resumo", "data")
    @classmethod
    def limpar_texto(cls, valor):
        if valor is not None:
            valor = " ".join(valor.split())
        return valor


# --------------------------------------------------
# ROBOTS.TXT
# --------------------------------------------------

def verificar_robots(client):
    regras = {}

    for instituicao, endereco in PORTAIS.items():
        dominio = httpx.URL(endereco).copy_with(path="/")
        url_robots = str(dominio).rstrip("/") + "/robots.txt"

        parser = RobotFileParser()
        parser.set_url(url_robots)

        try:
            logger.info("Verificando robots.txt: %s", instituicao)

            resposta = client.get(url_robots)

            if resposta.status_code == 200:
                parser.parse(resposta.text.splitlines())
                regras[instituicao] = parser
                logger.info("robots.txt consultado: %s", instituicao)

            elif resposta.status_code == 404:
                parser.parse([])
                regras[instituicao] = parser
                logger.warning("robots.txt nao encontrado: %s", instituicao)

            else:
                logger.warning(
                    "Nao foi possivel consultar robots.txt de %s: HTTP %s",
                    instituicao,
                    resposta.status_code
                )
                regras[instituicao] = None

        except httpx.HTTPError as erro:
            logger.error("Falha no robots.txt de %s: %s", instituicao, erro)
            regras[instituicao] = None

        time.sleep(INTERVALO)

    return regras


# --------------------------------------------------
# EXTRACAO COM BEAUTIFULSOUP
# --------------------------------------------------

def extrair_publicacoes(html, endereco, instituicao):
    soup = BeautifulSoup(html, "html.parser")
    publicacoes = []
    urls_visitadas = set()

    for seletor in SELETORES:
        for link in soup.select(seletor):
            href = link.get("href")

            if not href:
                continue

            url = urljoin(endereco, href)

            if not url.startswith(("http://", "https://")):
                continue

            titulo = link.get_text(" ", strip=True)

            if len(titulo) < 8:
                continue

            if url in urls_visitadas:
                continue

            urls_visitadas.add(url)

            if url.rstrip("/") == endereco.rstrip("/"):
                continue

            if url.split("?")[0].split("#")[0].endswith(
                (".jpg", ".png", ".pdf", ".jpeg")
            ):
                continue

            resumo = None
            data = None

            artigo = link.find_parent("article")

            if artigo:
                paragrafo = artigo.find("p")
                if paragrafo:
                    resumo = paragrafo.get_text(" ", strip=True)

                elemento_data = artigo.find("time")

                if elemento_data:
                    data = elemento_data.get("datetime") or elemento_data.get_text(
                        " ", strip=True
                    )

            publicacoes.append({
                "instituicao": instituicao,
                "titulo": titulo,
                "url": url,
                "resumo": resumo,
                "data": data,
            })

            if len(publicacoes) >= LIMITE:
                return publicacoes

    return publicacoes


# --------------------------------------------------
# COLETA ESTATICA COM HTTPX
# --------------------------------------------------

def coletar_com_httpx(client, instituicao, endereco, parser):
    if parser is None:
        logger.warning("%s: coleta ignorada por falha no robots.txt", instituicao)
        return []

    if not parser.can_fetch(USER_AGENT, endereco):
        logger.warning("%s: caminho bloqueado pelo robots.txt", instituicao)
        return []

    try:
        logger.info("Coletando publicacoes de %s", instituicao)

        resposta = client.get(endereco)
        resposta.raise_for_status()

        publicacoes = extrair_publicacoes(
            resposta.text,
            endereco,
            instituicao
        )

        logger.info(
            "%s: %d publicacoes encontradas via HTTPX",
            instituicao,
            len(publicacoes)
        )

        return publicacoes

    except httpx.HTTPError as erro:
        logger.error("Erro HTTP em %s: %s", instituicao, erro)
        return []

    finally:
        time.sleep(INTERVALO)


# --------------------------------------------------
# FALLBACK COM SELENIUM
# --------------------------------------------------

def coletar_com_selenium(instituicao, endereco, parser):
    if parser is None or not parser.can_fetch(USER_AGENT, endereco):
        logger.warning("Selenium nao autorizado para %s", instituicao)
        return []

    driver = None

    try:
        logger.info("Ativando Selenium para %s", instituicao)

        options = webdriver.ChromeOptions()
        options.add_argument("--headless=new")
        options.add_argument("--disable-gpu")
        options.add_argument("--no-sandbox")
        options.add_argument(f"--user-agent={USER_AGENT}")

        driver = webdriver.Chrome(options=options)
        driver.get(endereco)

        WebDriverWait(driver, 15).until(
            EC.presence_of_all_elements_located(
                (By.CSS_SELECTOR, "a[href]")
            )
        )

        html = driver.page_source

        publicacoes = extrair_publicacoes(
            html,
            endereco,
            instituicao
        )

        logger.info(
            "%s: %d publicacoes encontradas via Selenium",
            instituicao,
            len(publicacoes)
        )

        return publicacoes

    except TimeoutException:
        logger.warning("Tempo esgotado no Selenium: %s", instituicao)
        return []

    except Exception as erro:
        logger.error("Falha no Selenium de %s: %s", instituicao, erro)
        return []

    finally:
        if driver is not None:
            driver.quit()

        time.sleep(INTERVALO)


# --------------------------------------------------
# VALIDACAO E CONSOLIDACAO
# --------------------------------------------------

def validar_publicacoes(registros):
    validas = []

    for registro in registros:
        try:
            publicacao = PublicacaoIES.model_validate(registro)
            validas.append(publicacao)

        except Exception as erro:
            logger.warning("Publicacao invalida: %s", erro)

    return validas


# --------------------------------------------------
# EXPORTACAO JSON E CSV
# --------------------------------------------------

def salvar_resultados(publicacoes):
    caminho = Path(__file__).parent

    dados = [
        publicacao.model_dump(mode="json")
        for publicacao in publicacoes
    ]

    arquivo_json = caminho / "ies_piaui_dados.json"
    arquivo_csv = caminho / "ies_piaui_dados.csv"

    with open(arquivo_json, "w", encoding="utf-8") as arquivo:
        json.dump(dados, arquivo, ensure_ascii=False, indent=2)

    campos = ["instituicao", "titulo", "url", "resumo", "data"]

    with open(
        arquivo_csv,
        "w",
        newline="",
        encoding="utf-8-sig"
    ) as arquivo:
        escritor = csv.DictWriter(
            arquivo,
            fieldnames=campos
        )
        escritor.writeheader()
        escritor.writerows(dados)

    logger.info("JSON salvo em: %s", arquivo_json)
    logger.info("CSV salvo em: %s", arquivo_csv)


# --------------------------------------------------
# EXECUCAO PRINCIPAL
# --------------------------------------------------

def main():
    logger.info("INICIANDO COLETOR DE PORTAIS DO PIAUI")

    todas_publicacoes = []

    with httpx.Client(
        timeout=TIMEOUT,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT}
    ) as client:

        regras = verificar_robots(client)

        for instituicao, endereco in PORTAIS.items():

            logger.info("PROCESSANDO %s", instituicao)

            parser = regras.get(instituicao)

            publicacoes = coletar_com_httpx(
                client,
                instituicao,
                endereco,
                parser
            )

            # Fallback quando a coleta estatica nao encontra
            # a quantidade minima solicitada.
            if len(publicacoes) < LIMITE:
                logger.warning(
                    "%s: ativando fallback dinamico",
                    instituicao
                )

                dinamicas = coletar_com_selenium(
                    instituicao,
                    endereco,
                    parser
                )

                urls = {item["url"] for item in publicacoes}

                for item in dinamicas:
                    if item["url"] not in urls:
                        publicacoes.append(item)
                        urls.add(item["url"])

            todas_publicacoes.extend(publicacoes[:LIMITE])

    validadas = validar_publicacoes(todas_publicacoes)

    salvar_resultados(validadas)

    logger.info("=" * 50)
    logger.info("COLETA FINALIZADA")
    logger.info("Total de publicacoes validas: %d", len(validadas))

    for instituicao in PORTAIS:
        quantidade = sum(
            1 for item in validadas
            if item.instituicao == instituicao
        )
        logger.info("%s: %d publicacoes", instituicao, quantidade)


if __name__ == "__main__":
    main()