# AT08 - Web Scraping dos Portais do IFPI, UFPI e UESPI

Atividade acadêmica da disciplina de Tópicos Especiais em Programação.

## Objetivo

Desenvolver um coletor de publicações dos portais institucionais do IFPI, UFPI e UESPI utilizando técnicas de Web Scraping.

## Tecnologias utilizadas

- Python
- HTTPX
- BeautifulSoup
- Selenium
- Pydantic
- Pytest

## Funcionalidades

- Consulta aos arquivos robots.txt.
- Coleta de publicações com HTTPX.
- Extração de informações com BeautifulSoup.
- Fallback com Selenium.
- Validação dos dados com Pydantic.
- Exportação dos resultados em JSON e CSV.
- Testes automatizados com Pytest.

## Como executar

Instale as dependências:

```bash
pip install -r requirements.txt
```

Execute o coletor:

```bash
python coletor_ies_piaui.py
```

## Executar os testes

```bash
python -m pytest -v
```

## Resultado dos testes

6 testes automatizados aprovados.