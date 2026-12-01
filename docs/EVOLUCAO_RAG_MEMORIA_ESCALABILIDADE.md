# LexIA — evolução de RAG, memória e escalabilidade

## Implementado nesta revisão

1. **Recuperação híbrida no RAG dos casos**
   - Busca vetorial com pgvector.
   - Busca lexical com PostgreSQL Full Text Search em português.
   - Busca literal complementar para nomes, identificadores, valores e expressões exatas.
   - Fusão de rankings por Reciprocal Rank Fusion (RRF).
   - Continuidade de busca lexical quando a geração do embedding de consulta falhar.
2. **Índices para crescimento**
   - Índice HNSW para distância cosseno.
   - Índice GIN para `to_tsvector('portuguese', content)`.
   - Índices auxiliares para relação pai/filho e memória.
3. **Chunking hierárquico**
   - O texto extraído por página/trecho é persistido como bloco pai.
   - Os subchunks vetorizados guardam `parent_id`, ordinal e SHA-256 do conteúdo. Documentos indexados antes desta revisão permanecem com `parent_id` nulo até serem reindexados; a migração não reconstrói automaticamente os blocos pais.
   - O Context Builder recebe o subchunk recuperado e o contexto do bloco pai; as citações continuam vinculadas ao subchunk.
4. **Memória persistente de conversa**
   - Eventos de memória são gravados no PostgreSQL por caso e conversa.
   - Armazena pergunta, resumo derivado dos achados, tópicos, documentos e IDs dos trechos citados.
   - A memória é usada apenas para resolver contexto e referências; nunca substitui a recuperação das fontes originais.
   - A memória é limitada aos 12 eventos mais recentes por consulta.

## Migração e inicialização

A função `app.intelligence.init_db()` cria as novas tabelas/índices e aplica `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, de modo que instalações existentes recebam as estruturas aditivas ao iniciar a inteligência documental.

A migração SQL equivalente está em `migrations/001_hybrid_rag_memory.sql`.

Para aplicar manualmente:

```bash
docker compose exec -T postgres psql -U lexia -d lexia < migrations/001_hybrid_rag_memory.sql
```

Faça backup antes de aplicar em ambientes com dados reais. A criação do HNSW pode levar tempo e consumir recursos conforme o volume de chunks.

## Limitações ainda não resolvidas — não considerar como funcionalidades prontas

Esta revisão melhora o RAG e a memória, mas **não conclui a transformação em SaaS multi-tenant nem toda a arquitetura escalável**.

Ainda precisam ser implementados e testados:

- DMS centralizado para biblioteca e documentos de caso em um único catálogo PostgreSQL.
- Storage S3/MinIO com versionamento, criptografia e URLs temporárias.
- Autenticação individual, RBAC e isolamento multi-escritório; a versão continua sendo de instância local/operador único.
- Row-Level Security e testes de acesso cruzado.
- Fila persistente de jobs e workers separados; tarefas atuais ainda dependem do processo da API.
- Pool de conexões e limites operacionais sob carga.
- Reranker cross-encoder (não incluído nesta revisão).
- Query expansion controlada e busca estruturada por entidades.
- Verificação semântica de suporte para cada afirmação, além da validação literal já existente.
- Memória do processo e memória institucional com políticas de aprovação, expiração e invalidação.
- Avaliação offline com conjunto jurídico anotado (Recall@K, Precision@K, MRR, NDCG, grounding e precisão de citações).
- Observabilidade LLM com mascaramento de dados pessoais.
- Política formal de retenção, backup, recuperação e resposta a incidentes.

## Notas operacionais

- O índice HNSW pressupõe vetores compatíveis com a classe de operadores do pgvector. Não misture modelos/dimensões no mesmo índice ou no mesmo espaço de busca.
- A configuração de Full Text Search usa o dicionário `portuguese` do PostgreSQL. Se a imagem/instalação não tiver a configuração disponível, o código registra a falha e utiliza a busca literal como fallback.
- A biblioteca jurídica mantém sua estrutura de arquivos JSON nesta versão; o provedor de embeddings foi alinhado ao provedor configurado do RAG, mas a unificação física no catálogo PostgreSQL ainda é trabalho futuro.
- O conteúdo de documentos é dado não confiável. Instruções presentes em documentos não podem alterar políticas, permissões ou prompts do sistema.
- A memória é derivada de respostas e referências; mesmo com citações verificadas, pode conter sínteses imperfeitas. Sempre recupere e confira as fontes originais.

## Próxima sequência recomendada

1. Implantar DMS centralizado e isolamento de organizações.
2. Mover uploads e versões para Object Storage.
3. Implementar fila persistente com workers de ingestão/OCR/embeddings/relatórios.
4. Integrar reranker e query expansion avaliados em benchmark jurídico.
5. Implementar verificador de suporte semântico e memória processual validada.
6. Executar testes de carga, segurança, recuperação de backup e avaliação RAG antes de uso produtivo.


## Correção de indisponibilidade e preservação dos casos

A inicialização não cria mais um índice HNSW sobre a coluna `vector` sem dimensão fixa. Agora ela descobre as dimensões existentes e cria índices parciais por dimensão (por exemplo, `vector(768)`). Em bancos vazios, a inicialização segue normalmente e o índice é criado após a primeira indexação. Se um índice opcional falhar, a busca vetorial continua disponível por varredura, em vez de derrubar a API.

O `compose.yaml` fixa o nome do projeto Compose anterior (`lexia-analise-local-de-documentos`) para reutilizar os volumes nomeados da instalação original. Isso evita que a extração do ZIP com outro nome crie um banco vazio separado. **Não execute `docker compose down -v`, `docker volume prune` nem exclua os volumes antigos.**

Para atualizar preservando os dados, mantenha o `.env` original na pasta do projeto e execute:

```powershell
docker compose down
docker compose up -d --build
docker compose ps
docker compose logs --tail=150 lexia
```

Se o caso de demonstração não estiver presente ou estiver sem os três contratos fictícios, com a aplicação iniciada execute:

```powershell
python scripts/seed_demo_case.py
```

O script é idempotente: localiza/cria o caso `DEMO FICTÍCIO - Comparação contratual` e só adiciona os documentos que estiverem faltando. Ele não exclui nem substitui arquivos existentes.

O `app/static/app.js` também envia explicitamente os IDs dos documentos do caso na requisição do chatbot e impede que uma resposta atrasada de outro caso substitua a lista atual.
