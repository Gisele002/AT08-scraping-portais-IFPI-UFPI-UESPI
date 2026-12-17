import csv
import json

import httpx
import pytest
from urllib.robotparser import RobotFileParser

import coletor_ies_piaui as coletor


def criar_robots(permitir=True):
    parser = RobotFileParser()

    if permitir:
        parser.parse([
            "User-agent: *",
            "Allow: /"
        ])
    else:
        parser.parse([
            "User-agent: *",
            "Disallow: /"
        ])

    return parser


def test_validar_publicacao():
    dados = {
        "instituicao": "IFPI",
        "titulo": "Notícia de teste do IFPI",
        "url": "https://www.ifpi.edu.br/noticias/teste"
    }

    publicacao = coletor.PublicacaoIES.model_validate(dados)

    assert publicacao.instituicao == "IFPI"
    assert publicacao.titulo == "Notícia de teste do IFPI"


def test_rejeitar_url_invalida():
    dados = {
        "instituicao": "IFPI",
        "titulo": "Notícia de teste",
        "url": "endereco-invalido"
    }

    with pytest.raises(Exception):
        coletor.PublicacaoIES.model_validate(dados)


def test_extrair_publicacoes_html():
    html = """
    <html>
        <body>
            <article><h2><a href="/noticias/noticia-1">Notícia número um do IFPI</a></h2></article>
            <article><h2><a href="/noticias/noticia-2">Notícia número dois do IFPI</a></h2></article>
            <article><h2><a href="/noticias/noticia-3">Notícia número três do IFPI</a></h2></article>
            <article><h2><a href="/noticias/noticia-4">Notícia número quatro do IFPI</a></h2></article>
            <article><h2><a href="/noticias/noticia-5">Notícia número cinco do IFPI</a></h2></article>
        </body>
    </html>
    """

    resultado = coletor.extrair_publicacoes(
        html,
        "https://www.ifpi.edu.br/noticias",
        "IFPI"
    )

    assert len(resultado) == 5
    assert resultado[0]["instituicao"] == "IFPI"
    assert resultado[0]["titulo"] == "Notícia número um do IFPI"
    assert resultado[0]["url"] == "https://www.ifpi.edu.br/noticias/noticia-1"

    for publicacao in resultado:
        assert publicacao["titulo"]
        assert publicacao["url"].startswith("https://")


def test_bloquear_coleta_quando_robots_proibe(monkeypatch):
    monkeypatch.setattr(coletor.time, "sleep", lambda _: None)

    class ClienteFalso:
        def get(self, endereco):
            pytest.fail("A requisição não deveria ser realizada.")

    resultado = coletor.coletar_com_httpx(
        ClienteFalso(),
        "IFPI",
        "https://www.ifpi.edu.br/noticias",
        criar_robots(permitir=False)
    )

    assert resultado == []


def test_tratar_erro_http(monkeypatch):
    monkeypatch.setattr(coletor.time, "sleep", lambda _: None)

    class ClienteFalso:
        def get(self, endereco):
            raise httpx.ConnectError("Falha de conexão")

    resultado = coletor.coletar_com_httpx(
        ClienteFalso(),
        "IFPI",
        "https://www.ifpi.edu.br/noticias",
        criar_robots()
    )

    assert resultado == []


def test_fallback_selenium(monkeypatch):
    monkeypatch.setattr(coletor.time, "sleep", lambda _: None)

    navegador_fechado = False
    espera_executada = False
    argumentos_navegador = []

    class NavegadorFalso:
        page_source = "<html><body>Conteúdo de teste</body></html>"

        def get(self, endereco):
            pass

        def quit(self):
            nonlocal navegador_fechado
            navegador_fechado = True

    class EsperaFalsa:
        def until(self, condicao):
            nonlocal espera_executada
            espera_executada = True
            return True

    navegador = NavegadorFalso()

    def criar_navegador(options):
        argumentos_navegador.extend(options.arguments)
        return navegador

    monkeypatch.setattr(
        coletor.webdriver,
        "Chrome",
        criar_navegador
    )

    monkeypatch.setattr(
        coletor,
        "WebDriverWait",
        lambda *args: EsperaFalsa()
    )

    monkeypatch.setattr(
        coletor,
        "extrair_publicacoes",
        lambda html, endereco, instituicao: [
            {
                "instituicao": instituicao,
                "titulo": "Notícia carregada pelo Selenium",
                "url": "https://www.ifpi.edu.br/noticias/teste",
                "resumo": None,
                "data": None
            }
        ]
    )

    resultado = coletor.coletar_com_selenium(
        "IFPI",
        "https://www.ifpi.edu.br/noticias",
        criar_robots()
    )

    assert len(resultado) == 1
    assert resultado[0]["titulo"] == "Notícia carregada pelo Selenium"

    assert "--headless=new" in argumentos_navegador
    assert espera_executada is True
    assert navegador_fechado is True


def test_main_continua_quando_um_portal_falha(monkeypatch):
    monkeypatch.setattr(coletor.time, "sleep", lambda _: None)

    processados = []
    resultado_salvo = []

    class ClienteFalso:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def get(self, endereco):
            if "ifpi.edu.br" in endereco:
                raise httpx.ConnectError("Falha simulada no IFPI")

            requisicao = httpx.Request("GET", endereco)

            return httpx.Response(
                200,
                request=requisicao,
                text="<html><body>Teste</body></html>"
            )

    monkeypatch.setattr(
        coletor.httpx,
        "Client",
        lambda **kwargs: ClienteFalso()
    )

    monkeypatch.setattr(
        coletor,
        "verificar_robots",
        lambda client: {
            instituicao: criar_robots()
            for instituicao in coletor.PORTAIS
        }
    )

    def extrair_teste(html, endereco, instituicao):
        processados.append(instituicao)

        return [
            {
                "instituicao": instituicao,
                "titulo": f"Publicação de teste número {i} da {instituicao}",
                "url": f"https://exemplo.com/{instituicao.lower()}/{i}",
                "resumo": None,
                "data": None
            }
            for i in range(1, 6)
        ]

    monkeypatch.setattr(
        coletor,
        "extrair_publicacoes",
        extrair_teste
    )

    monkeypatch.setattr(
        coletor,
        "coletar_com_selenium",
        lambda *args: []
    )

    monkeypatch.setattr(
        coletor,
        "salvar_resultados",
        lambda publicacoes: resultado_salvo.extend(publicacoes)
    )

    coletor.main()

    assert "IFPI" not in processados
    assert "UFPI" in processados
    assert "UESPI" in processados

    assert len(resultado_salvo) == 10

    assert all(
        item.instituicao in ["UFPI", "UESPI"]
        for item in resultado_salvo
    )


def test_exportacao_json_csv(monkeypatch, tmp_path):
    monkeypatch.setattr(
        coletor,
        "__file__",
        str(tmp_path / "coletor_ies_piaui.py")
    )

    publicacao = coletor.PublicacaoIES(
        instituicao="IFPI",
        titulo="Notícia de teste para exportação",
        url="https://www.ifpi.edu.br/noticias/teste",
        resumo="Resumo da notícia",
        data="17/12/2026"
    )

    coletor.salvar_resultados([publicacao])

    arquivo_json = tmp_path / "ies_piaui_dados.json"
    arquivo_csv = tmp_path / "ies_piaui_dados.csv"

    assert arquivo_json.exists()
    assert arquivo_csv.exists()

    with open(arquivo_json, "r", encoding="utf-8") as arquivo:
        dados_json = json.load(arquivo)

    assert len(dados_json) == 1
    assert dados_json[0]["instituicao"] == "IFPI"
    assert dados_json[0]["titulo"] == "Notícia de teste para exportação"

    with open(arquivo_csv, "r", encoding="utf-8-sig", newline="") as arquivo:
        leitor = csv.DictReader(arquivo)
        dados_csv = list(leitor)

    assert len(dados_csv) == 1
    assert dados_csv[0]["instituicao"] == "IFPI"
    assert dados_csv[0]["titulo"] == "Notícia de teste para exportação"

    assert dados_json[0]["url"] == dados_csv[0]["url"]