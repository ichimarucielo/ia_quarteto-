# IA Quarteto · DEPLOYMENT

Use Python 3.12 em ambiente exclusivo. Execute `py -3.12 -m venv .venv` e `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` em PowerShell. Provisione QUARTETO_MAPPING com caminho absoluto para CSV privado aprovado e QUARTETO_PRIVATE=1. O CSV é UTF-8 com separador ponto e vírgula e cabeçalho Conta, Descrição Conta e Plataforma. Proteja-o contra escrita pelos operadores. Não copie dados históricos para a instalação.
