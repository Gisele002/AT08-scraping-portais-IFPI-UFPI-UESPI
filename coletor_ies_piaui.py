import csv
import json
import logging
import time
from pathlib import Path
from typing import Optional, Sequence
from urllib.parse import urljoin, urlparse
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


# Utiliza os certificados confiáveis do Windows
truststore.inject_into_ssl()


# ============================================================
# CONFIGURAÇÕES
# ============================================================

PORTAIS = {
    "IFPI": "https://www.ifpi.edu.br/noticias",
    "UFPI": "https://ufpi.br/",
    "UESPI": "https://uespi.br/",
}

USER_AGENT = "ColetorIESPiaui/1.0 (atividade academica)"
TIMEOUT = 15.0
INTERVALO = 1.0
LIMITE = 5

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


# ============================================================
# LOG
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

logger = logging.getLogger(__name__)


# ============================================================
# MODELO DE DADOS
# ============================================================

RegistroPublicacao = dict[str, str | None]


class PublicacaoIES(BaseModel):
    instituicao: str
    titulo: str
    url: HttpUrl
    resumo: Optional[str] = None
    data: Optional[str] = None

    @field_validator("instituicao", "titulo", "resumo", "data")
    @classmethod
    def limpar_texto(cls, valor: str | None) -> str | None:
        if valor is not None:
            valor = " ".join(valor.split())
        return valor


# ============================================================
# VERIFICAÇÃO DO ROBOTS.TXT
# ============================================================

def verificar_robots(
    client: httpx.Client,
) -> dict[str, RobotFileParser | None]:

    regras: dict[str, RobotFileParser | None] = {}

    for instituicao, endereco in PORTAIS.items():

        dominio = httpx.URL(endereco).copy_with(path="/")
        url_robots = str(dominio).rstrip("/") + "/robots.txt"

        parser = RobotFileParser()
        parser.set_url(url_robots)

        try:
            logger.info(
                "[%s] Consultando robots.txt: %s",
                instituicao,
                url_robots,
            )

            resposta = client.get(url_robots)

            if resposta.status_code == 200:
                parser.parse(resposta.text.splitlines())
                regras[instituicao] = parser

                permitido = parser.can_fetch(USER_AGENT, endereco)

                logger.info(
                    "[%s] Acesso à página inicial: %s",
                    instituicao,
                    "PERMITIDO" if permitido else "BLOQUEADO",
                )

            elif resposta.status_code == 404:
                logger.warning(
                    "[%s] robots.txt não encontrado. "
                    "Não foram encontradas regras de bloqueio.",
                    instituicao,
                )

                parser.parse([])
                regras[instituicao] = parser

            else:
                logger.error(
                    "[%s] Não foi possível consultar robots.txt. "
                    "Status HTTP: %s",
                    instituicao,
                    resposta.status_code,
                )

                regras[instituicao] = None

        except httpx.HTTPError as erro:
            logger.error(
                "[%s] Erro ao consultar robots.txt: %s",
                instituicao,
                erro,
            )

            regras[instituicao] = None

        # Respeita o intervalo entre as requisições
        time.sleep(INTERVALO)

    return regras


# ============================================================
# EXTRAÇÃO DE PUBLICAÇÕES COM BEAUTIFULSOUP
# ============================================================

def extrair_publicacoes(
    html: str,
    endereco: str,
    instituicao: str,
) -> list[RegistroPublicacao]:

    soup = BeautifulSoup(html, "html.parser")

    registros: list[RegistroPublicacao] = []
    urls_encontradas: set[str] = set()

    for seletor in SELETORES:

        elementos = soup.select(seletor)

        for elemento in elementos:

            href = elemento.get("href")

            if not href:
                continue

            url_completa = urljoin(endereco, href)
            url_info = urlparse(url_completa)

            if url_info.scheme not in ("http", "https"):
                continue

            if url_completa in urls_encontradas:
                continue

            if url_completa.rstrip("/") == endereco.rstrip("/"):
                continue

            caminho = url_info.path.lower()

            if caminho.endswith(
                (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp")
            ):
                continue

            titulo = elemento.get_text(" ", strip=True)
            titulo = " ".join(titulo.split())

            if len(titulo) < 8:
                continue

            urls_encontradas.add(url_completa)

            resumo = None
            data = None

            artigo = elemento.find_parent("article")

            if artigo:
                texto_artigo = artigo.get_text(" ", strip=True)
                texto_artigo = " ".join(texto_artigo.split())

                if texto_artigo and texto_artigo != titulo:
                    resumo = texto_artigo[:500]

                elemento_data = artigo.find("time")

                if elemento_data:
                    data = (
                        elemento_data.get("datetime")
                        or elemento_data.get_text(" ", strip=True)
                    )

            registros.append(
                {
                    "instituicao": instituicao,
                    "titulo": titulo,
                    "url": url_completa,
                    "resumo": resumo,
                    "data": data,
                }
            )

            if len(registros) >= LIMITE:
                return registros

    return registros


# ============================================================
# COLETA ESTÁTICA COM HTTPX
# ============================================================

def coletar_com_httpx(
    client: httpx.Client,
    instituicao: str,
    endereco: str,
    parser: RobotFileParser | None,
) -> list[RegistroPublicacao]:

    if parser is None:
        logger.warning(
            "[%s] Coleta cancelada: não foi possível verificar robots.txt.",
            instituicao,
        )
        return []

    if not parser.can_fetch(USER_AGENT, endereco):
        logger.warning(
            "[%s] Coleta bloqueada pelas regras do robots.txt.",
            instituicao,
        )
        return []

    try:
        logger.info(
            "[%s] Acessando portal com HTTPX: %s",
            instituicao,
            endereco,
        )

        resposta = client.get(endereco)
        resposta.raise_for_status()

        registros = extrair_publicacoes(
            resposta.text,
            endereco,
            instituicao,
        )

        logger.info(
            "[%s] Publicações encontradas com HTTPX: %s",
            instituicao,
            len(registros),
        )

        return registros

    except httpx.HTTPError as erro:
        logger.error(
            "[%s] Erro durante a coleta com HTTPX: %s",
            instituicao,
            erro,
        )

        return []

    finally:
        time.sleep(INTERVALO)


# ============================================================
# COLETA DINÂMICA COM SELENIUM
# ============================================================

def coletar_com_selenium(
    instituicao: str,
    endereco: str,
    parser: RobotFileParser | None,
) -> list[RegistroPublicacao]:

    if parser is None:
        logger.warning(
            "[%s] Selenium não executado: robots.txt não foi verificado.",
            instituicao,
        )
        return []

    if not parser.can_fetch(USER_AGENT, endereco):
        logger.warning(
            "[%s] Selenium bloqueado pelas regras do robots.txt.",
            instituicao,
        )
        return []

    driver = None

    try:
        logger.info(
            "[%s] Iniciando coleta dinâmica com Selenium.",
            instituicao,
        )

        opcoes = webdriver.ChromeOptions()

        opcoes.add_argument("--headless=new")
        opcoes.add_argument("--disable-gpu")
        opcoes.add_argument("--no-sandbox")
        opcoes.add_argument(f"--user-agent={USER_AGENT}")

        driver = webdriver.Chrome(options=opcoes)

        driver.get(endereco)

        WebDriverWait(driver, TIMEOUT).until(
            EC.presence_of_all_elements_located(
                (By.CSS_SELECTOR, "a[href]")
            )
        )

        registros = extrair_publicacoes(
            driver.page_source,
            endereco,
            instituicao,
        )

        logger.info(
            "[%s] Publicações encontradas com Selenium: %s",
            instituicao,
            len(registros),
        )

        return registros

    except TimeoutException:
        logger.warning(
            "[%s] Tempo esgotado aguardando o carregamento da página.",
            instituicao,
        )

        return []

    except Exception as erro:
        logger.error(
            "[%s] Erro durante a coleta com Selenium: %s",
            instituicao,
            erro,
        )

        return []

    finally:
        if driver is not None:
            driver.quit()

        time.sleep(INTERVALO)


# ============================================================
# VALIDAÇÃO COM PYDANTIC
# ============================================================

def validar_publicacoes(
    registros: list[RegistroPublicacao],
) -> list[PublicacaoIES]:

    publicacoes_validas: list[PublicacaoIES] = []

    for registro in registros:

        try:
            publicacao = PublicacaoIES.model_validate(registro)
            publicacoes_validas.append(publicacao)

        except Exception as erro:
            logger.warning(
                "Publicação descartada por erro de validação: %s",
                erro,
            )

    return publicacoes_validas


# ============================================================
# EXPORTAÇÃO PARA JSON E CSV
# ============================================================

def salvar_resultados(
    publicacoes: Sequence[PublicacaoIES],
    diretorio: Path | None = None,
) -> None:

    pasta = diretorio if diretorio is not None else Path(__file__).parent
    pasta.mkdir(parents=True, exist_ok=True)

    caminho_json = pasta / "ies_piaui_dados.json"
    caminho_csv = pasta / "ies_piaui_dados.csv"

    dados = [
        publicacao.model_dump(mode="json")
        for publicacao in publicacoes
    ]

    # Exportação JSON
    with open(caminho_json, "w", encoding="utf-8") as arquivo:
        json.dump(
            dados,
            arquivo,
            ensure_ascii=False,
            indent=2,
        )

    # Exportação CSV
    if dados:
        with open(
            caminho_csv,
            "w",
            newline="",
            encoding="utf-8-sig",
        ) as arquivo:

            escritor = csv.DictWriter(
                arquivo,
                fieldnames=[
                    "instituicao",
                    "titulo",
                    "url",
                    "resumo",
                    "data",
                ],
            )

            escritor.writeheader()
            escritor.writerows(dados)

    else:
        with open(
            caminho_csv,
            "w",
            newline="",
            encoding="utf-8-sig",
        ) as arquivo:

            escritor = csv.DictWriter(
                arquivo,
                fieldnames=[
                    "instituicao",
                    "titulo",
                    "url",
                    "resumo",
                    "data",
                ],
            )

            escritor.writeheader()

    logger.info("Arquivo JSON salvo em: %s", caminho_json)
    logger.info("Arquivo CSV salvo em: %s", caminho_csv)


# ============================================================
# EXECUÇÃO PRINCIPAL
# ============================================================

def main() -> None:

    logger.info("Iniciando coletor de publicações das IES do Piauí.")

    todos_registros: list[RegistroPublicacao] = []

    cabecalhos = {
        "User-Agent": USER_AGENT,
    }

    with httpx.Client(
        timeout=TIMEOUT,
        follow_redirects=True,
        headers=cabecalhos,
    ) as client:

        # Primeiro verifica as regras de todos os portais
        regras_robots = verificar_robots(client)

        # Depois realiza a coleta individualmente
        for instituicao, endereco in PORTAIS.items():

            logger.info("=" * 55)
            logger.info("Iniciando coleta: %s", instituicao)

            parser = regras_robots.get(instituicao)

            try:
                registros = coletar_com_httpx(
                    client,
                    instituicao,
                    endereco,
                    parser,
                )

                # Aciona Selenium quando a coleta estática
                # não encontra a quantidade esperada.
                if len(registros) < LIMITE:

                    logger.info(
                        "[%s] Acionando Selenium como alternativa.",
                        instituicao,
                    )

                    registros_dinamicos = coletar_com_selenium(
                        instituicao,
                        endereco,
                        parser,
                    )

                    urls_existentes = {
                        registro["url"]
                        for registro in registros
                    }

                    for registro in registros_dinamicos:

                        if registro["url"] not in urls_existentes:
                            registros.append(registro)
                            urls_existentes.add(registro["url"])

                registros = registros[:LIMITE]

                todos_registros.extend(registros)

                logger.info(
                    "[%s] Total de publicações coletadas: %s",
                    instituicao,
                    len(registros),
                )

            except Exception as erro:
                logger.exception(
                    "[%s] Falha inesperada. "
                    "A coleta das outras instituições continuará. Erro: %s",
                    instituicao,
                    erro,
                )

    # Valida todos os registros antes de salvar
    publicacoes_validas = validar_publicacoes(todos_registros)

    # Salva os resultados
    salvar_resultados(publicacoes_validas)

    logger.info("=" * 55)
    logger.info("Coleta finalizada.")
    logger.info(
        "Total de publicações válidas: %s",
        len(publicacoes_validas),
    )

    for instituicao in PORTAIS:
        quantidade = sum(
            1
            for publicacao in publicacoes_validas
            if publicacao.instituicao == instituicao
        )

        logger.info(
            "%s: %s publicação(ões)",
            instituicao,
            quantidade,
        )


# ============================================================
# PONTO DE ENTRADA
# ============================================================

if __name__ == "__main__":
    main()