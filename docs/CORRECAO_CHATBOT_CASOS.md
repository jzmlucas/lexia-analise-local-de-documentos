# Correção — chatbot e documentos dos casos

## Causas tratadas

- O índice HNSW era criado diretamente sobre uma coluna `vector` sem dimensão declarada. A inicialização agora cria índices de expressão parciais por dimensão efetivamente encontrada (ex.: `vector(768)`). Em caso de falha na criação do índice opcional, a inicialização continua e a busca vetorial segue disponível sem o índice.
- O nome do projeto Compose foi fixado para `lexia-analise-local-de-documentos`, que corresponde ao nome da pasta original do pacote recebido. Assim, o Compose volta a apontar para os volumes nomeados antigos em vez de criar uma instalação vazia com outro prefixo.
- O frontend envia ao chatbot os IDs dos documentos carregados no caso selecionado.
- Uma resposta atrasada de uma seleção anterior não pode substituir a lista de documentos do caso atual.

## Atualização sem apagar dados

1. Preserve o arquivo `.env` que já contém seus tokens e senhas.
2. Extraia a nova versão em uma pasta de trabalho.
3. Na pasta da nova versão, execute `docker compose down`.
4. Execute `docker compose up -d --build`.
5. Confira `docker compose ps` e `docker compose logs --tail=150 lexia`.

Não execute `docker compose down -v` nem `docker volume prune`. Esses comandos podem apagar volumes com os casos e documentos.

## Recuperar a demonstração fictícia

Se o caso não aparecer com documentos depois de reconectar os volumes, execute `python scripts/seed_demo_case.py`. Ele cria ou localiza `DEMO FICTÍCIO - Comparação contratual` e adiciona somente os três contratos fictícios ausentes. Não altera nem exclui arquivos existentes.

## Validação desta revisão

- 61 testes automatizados aprovados no ambiente de testes.
- Sintaxe Python validada.
- Sintaxe JavaScript validada.
- Não foi possível executar Docker/PostgreSQL/pgvector reais neste ambiente; a validação final de integração deve ser feita após subir os serviços na máquina local.
