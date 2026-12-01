# Histórico de versões

## 0.2.0-alpha.1 — 2026-12-01

Primeira etapa da central de documentos do LexIA.

- Acesso local sem autenticação HTTP Basic; Compose publica a aplicação em `127.0.0.1`.
- Gemini como provedor principal na configuração de exemplo e no Compose, com chave apenas no `.env` privado.
- Seleção de até 100 arquivos por envio, respeitando 30 MB por arquivo e 120 MB por lote no fluxo atual.
- Novos formatos de áudio (MP3, WAV, M4A, OGG, FLAC e WebM), com transcrição local e marcações temporais quando o modelo Whisper está instalado.
- Linha do tempo preliminar com origem dos trechos e confirmação do conjunto de documentos antes da análise.
- Orquestração com papéis de seleção de ferramentas, análise e apoio à decisão; alternativas sem fonte reconhecida são descartadas.
- Ferramenta de conferência de valores com aritmética decimal e gráfico simples dos valores informados manualmente.

### Limites desta versão de desenvolvimento

- O upload ainda processa arquivos em memória e não possui fila persistente nem retomada após reinício.
- A cronologia identifica datas explícitas; correção de acontecimentos e classificação de datas ainda não estão disponíveis.
- A biblioteca permanece indexada em arquivos JSON; a migração integral para PostgreSQL/pgvector ainda não foi feita.
- O motor de cálculos não possui perfis jurídicos, índices ou calendários configuráveis.
- Transcrição e orquestração dependem da instalação das novas dependências; o modelo de áudio é baixado na primeira utilização.
- Gráficos e relatórios avançados para dados extraídos ainda não estão implementados.

## 0.1.0 — versão inicial

- Análise jurídica local, ingestão de documentos, consultas por caso, biblioteca de referências e relatórios.
