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
        </body>
    </html>
    """

    resultado = coletor.extrair_publicacoes(
        html,
        "https://www.ifpi.edu.br/noticias",
        "IFPI"
    )

    assert len(resultado) == 3
    assert resultado[0]["instituicao"] == "IFPI"
    assert resultado[0]["titulo"] == "Notícia número um do IFPI"
    assert resultado[0]["url"] == "https://www.ifpi.edu.br/noticias/noticia-1"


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

    class NavegadorFalso:
        page_source = "<html><body>Conteúdo de teste</body></html>"

        def get(self, endereco):
            pass

        def quit(self):
            pass

    class EsperaFalsa:
        def until(self, condicao):
            return True

    navegador = NavegadorFalso()

    monkeypatch.setattr(
        coletor.webdriver,
        "Chrome",
        lambda options: navegador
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