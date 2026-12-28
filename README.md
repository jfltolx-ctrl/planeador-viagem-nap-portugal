# Planeador de Viagem NAP Portugal

Protótipo **independente e não oficial** de planeamento de viagens em transporte
público em Portugal, construído sobre os feeds GTFS catalogados no
[NAP Portugal](https://nap-portugal.imt-ip.pt/) (Ponto de Acesso Nacional).
Sem ligação oficial ao IMT/NAP nem aos operadores. Os horários são os
planeados publicados pelos operadores — confirme sempre com o operador.
Não apresenta tarifas.

## O que faz

- Autocomplete de paragens/estações reais das redes integradas.
- Itinerários diretos e com um transbordo (incluindo caminhada até ~600 m
  entre paragens de redes diferentes), por data e hora de partida.
- Mapa de cobertura: distribuição espacial das paragens das redes integradas
  em Portugal continental e ilhas (grelha de densidade por rede, com filtro).
  Zonas sem pontos significam apenas «sem cobertura integrada/catalogada nos
  dados usados», não ausência real de transporte público.
- **Indicadores territoriais**: paragens, linhas, redes, quota e densidade
  por 100 km² para as **21 comunidades intermunicipais, 2 áreas
  metropolitanas (Porto e Lisboa — Grande Lisboa + Península de Setúbal),
  Madeira e Açores** (25 entidades), com detalhe por subárea/ilha.
  Atribuição por coordenadas às fronteiras NUTS III 2024 do Eurostat/GISCO
  (simplificadas, em `territories.json`). Em 2026-12-28: 37.716 paragens
  atribuídas, 24/25 entidades com cobertura integrada; Açores com 0
  paragens integradas (sem GTFS aberto integrado — lacuna de dados, não
  ausência de transporte).
- **Interoperabilidade**: metadados **mobilityDCAT-AP** (Turtle e JSON-LD)
  gerados do catálogo publicado do NAP (87 registos em 2026-12-28) e das
  14 redes integradas, com verificações de propriedades obrigatórias e
  lacunas declaradas (periodicidade, licença e contacto não constam do
  catálogo — não inventados; não é validação SHACL oficial do NAPCORE).
  Inclui a **minuta v0.1 de perfil NeTEx português**
  ([`docs/perfil-netex-pt-v0.1.md`](docs/perfil-netex-pt-v0.1.md) +
  [exemplo XML](docs/exemplo-netex-pt.xml)): proposta **independente e não
  oficial**, derivada do EPIP e dos campos reais dos feeds. O inventário
  DATA4PT já lista Portugal como «Specified and in use».
- Vista de cobertura e fontes com estado, validade e última sincronização.

## Redes integradas (14)

CP, Fertagus, Metropolitano de Lisboa, TCB, Lousada (CIM Tâmega e Sousa),
MTS, Apanha-me (Loulé), **Carris**, **Carris Metropolitana**, Mobi Cascais,
BUSWAY Coimbra, BUSWAY CIRA (Aveiro), Madeira e CIM Alto Tâmega e Barroso.
A lista, com IDs do registo NAP e URLs, está em [`feeds.json`](feeds.json).
Os restantes registos do catálogo NAP (87 publicados) não são integrados:
GTFS-RT, NeTEx de exemplo antigos, páginas de dataset sem ficheiro
descarregável ou conjuntos sem horários de transporte público.

Notas de fonte:

- Carris: registo NAP 10217, `https://gateway.carris.pt/gateway/gtfs/api/v2.8/GTFS`.
- Carris Metropolitana: registo NAP 159 aponta para
  <https://github.com/carrismetropolitana/gtfs>, que indica o URL sempre
  atualizado `https://api.carrismetropolitana.pt/gtfs` (licença CC-BY-4.0
  no repositório oficial do GTFS; atribuição à TML / Carris Metropolitana).

## Como executar

Requer apenas Python 3.10+ (biblioteca padrão, sem dependências).

```bash
python3 sync.py            # catálogo NAP + todos os feeds -> data.db
python3 server.py          # http://localhost:8080
```

Importar só algumas redes: `python3 sync.py --only carris,carris-metropolitana`.
Opções: `--no-catalog` (saltar o catálogo NAP), `--force-unlock` (ignorar
lock), variáveis `SYNC_RETRIES` (tentativas por download, omissão 3, com
backoff) e `SYNC_LOCK_TTL` (idade máxima do lock em segundos, omissão 7200).

A importação é feita **em streaming**: download em blocos, leitura do ZIP
linha a linha e inserção em batches de 2.000 registos, guardando apenas os
campos necessários. É assim que feeds grandes (Carris: `stop_times.txt`
≈136 MB; Carris Metropolitana: ≈585 MB descomprimidos) são importados sem
carregar o ficheiro inteiro em memória. Robustez: downloads com **retries
e backoff** e timeout por leitura; **lock de sincronização expirável**
(processo morto ou lock antigo é recuperado, evitando importações presas);
validação mínima do ZIP antes de substituir dados. Se um feed falhar,
mantém-se a última versão válida (`erro_com_versao_anterior`) e o catálogo
NAP anterior é igualmente preservado em caso de falha.

## Deploy

### Cloudflare Pages (estático, sem custos, sem servidor permanente)

Versão recomendada para publicação gratuita: a sincronização GTFS/catálogo
acontece **em build**, os dados são exportados em JSON compacto e
particionado por rede, e o cálculo de itinerários (diretos e com 1
transbordo, incluindo caminhada até ~600 m) é feito **no browser**. O
browser descarrega só o manifest, o índice de paragens e os ficheiros das
redes necessárias; num transbordo entre redes avalia as redes de
origem/destino e até 3 redes adicionais mais próximas do ponto de
transbordo (limite declarado na interface, para não descarregar todas as
redes num telemóvel). Inclui mapa de cobertura agregado, indicadores
territoriais, downloads mobilityDCAT-AP (Turtle/JSON-LD), catálogo NAP em
JSON e docs do perfil NeTEx.

```bash
python3 build_static.py --sync --out dist   # sincroniza + gera dist/
# publicar dist/ no Cloudflare Pages, ou localmente:
python3 -m http.server -d dist 8080
```

Configuração no Cloudflare Pages (ligar ao repositório GitHub):

- **Build command:** `python3 build_static.py --sync --out dist`
- **Build output directory:** `dist`
- Sem variáveis de ambiente nem segredos para a build em si.

Atualização diária dos dados, duas opções gratuitas:

1. **GitHub Actions** (`.github/workflows/static-pages.yml`): corre
   diariamente (~05:17 UTC), sincroniza, gera `dist/` e publica com
   Wrangler. Requer os segredos do repositório `CLOUDFLARE_API_TOKEN`
   (permissão Cloudflare Pages: Edit) e `CLOUDFLARE_ACCOUNT_ID`. Nota: a
   integração que publicou este repositório não tem permissão para escrever
   workflows — o ficheiro pode ter de ser adicionado manualmente no GitHub.
2. **Deploy Hook do Cloudflare Pages** + agendamento externo (ex.: cron do
   GitHub Actions só com `curl -X POST <deploy-hook>`, ou serviço de cron
   gratuito): cada chamada volta a correr a build ligada ao repositório,
   incluindo a sincronização. O URL do hook é um segredo — não o commite.

Limites verificados em 2026-12-28 (Cloudflare Pages Free): **20.000
ficheiros por site, 25 MiB por ficheiro, 500 builds/mês**. A build falha se
algum ficheiro exceder 25 MiB e reporta contagens/tamanhos. As viagens são
deduplicadas em padrões (sequência de paragens + tempos relativos), por isso
cada rede fica num único JSON muito menor que os `stop_times` brutos.
Limites da versão estática: os dados são os da última build (a data está no
topo da página e em `data/manifest.json`); a build **aborta** se o catálogo
NAP vier vazio ou alguma rede ficar sem paragens (para o deploy diário
manter a versão anterior online em vez de publicar uma degradada;
`--allow-missing` força a publicação); sem tarifas, sem tempo real, máximo
1 transbordo.

### Servidor Python (alternativa)

- Qualquer servidor com Python: `DB_PATH=/caminho/data.db PORT=8080 python3 server.py`,
  atrás de um reverse proxy HTTPS. Agende `python3 sync.py` diariamente
  (cron/systemd timer) para manter os horários atualizados.
- Docker: `docker build -t planeador-nap . && docker run -p 8080:8080 planeador-nap`
  (o `Dockerfile` sincroniza no arranque; para produção, monte um volume
  com `data.db` sincronizado à parte).

## Arquitetura

- `feeds.json` — fontes GTFS integradas (registo NAP, URL, modo).
- `territories.json` — entidades territoriais (21 CIM, 2 AM, Madeira,
  Açores) e fronteiras NUTS III 2024 simplificadas (Eurostat/GISCO).
- `sync.py` — catálogo NAP + importação GTFS em streaming para SQLite
  (`data.db`, não versionado), com retries, lock expirável e preservação da
  última versão válida.
- `server.py` — API JSON (`/api/state`, `/api/search`, `/api/coverage`,
  `/api/territories`, `/api/catalog`, `/api/interoperability`,
  `/api/mobilitydcat.ttl`, `/api/mobilitydcat.jsonld`, `/api/plan`) +
  ficheiros estáticos e `docs/`, só com a biblioteca padrão.
- `public/index.html` — interface da versão servidor (planeador, mapa de
  cobertura em canvas sem mapa base de terceiros, indicadores territoriais,
  interoperabilidade).
- `build_static.py` + `static/` (`index.html`, `app.js`) — build estática
  para Cloudflare Pages: exporta `dist/` com JSON particionado por rede
  (`data/feeds/<rede>.json`, viagens deduplicadas em padrões), índice de
  paragens, cobertura agregada, indicadores, interoperabilidade e downloads
  mobilityDCAT-AP; o cálculo de itinerários corre no browser.
- `wrangler.toml` — configuração Cloudflare Pages (`dist/`).
- `.github/workflows/static-pages.yml` — build + deploy diário gratuito
  (requer segredos Cloudflare; ver secção Deploy).
- `docs/` — minuta v0.1 do perfil NeTEx português e exemplo XML mínimo.
- `tests/` — testes locais com GTFS sintético, incluindo a build estática
  (`python3 -m unittest discover -s tests`).

## Dados, licenças e atribuições

- A licença do código (ver abaixo) **não** cobre os dados GTFS: cada feed
  mantém os termos do operador/fornecedor catalogado no NAP. Este
  repositório **não redistribui os feeds brutos**; o código descarrega-os
  das fontes oficiais na sincronização.
- Carris Metropolitana: CC-BY-4.0 (atribuição à TML — Transportes
  Metropolitanos de Lisboa / Carris Metropolitana).
- Restantes feeds: termos declarados por cada fornecedor no respetivo
  registo do NAP Portugal; onde não forem claros, não redistribua os dados.
- Catálogo de metadados: NAP Portugal (IMT). Os metadados mobilityDCAT-AP
  gerados derivam desse catálogo; campos em falta na fonte ficam em falta.
- Fronteiras territoriais: © Eurostat/GISCO (NUTS 2024), simplificadas;
  reutilização com atribuição nos termos da Comissão Europeia.

## Licença do código

**MIT** — ver [`LICENSE`](LICENSE) (copyright: Planeador de Viagem NAP
Portugal contributors). A licença cobre apenas o código e a documentação
deste repositório, não os dados dos operadores/fornecedores (ver acima).

## Limites conhecidos

- No máximo um transbordo; sem tarifas, sem tempo real (GTFS-RT não usado).
- Cobertura limitada às 14 redes integradas; o resto do país pode ter
  transporte público sem dados GTFS integrados aqui.
- Validade dos feeds varia (ex.: Metropolitano de Lisboa e TCB com feeds
  válidos só até 2026-12-31 nas sincronizações de 2026-12-26/28, sem
  validade alargada; a Carris importava com dificuldade em 2026-12-28,
  mantendo a versão anterior). Sincronize regularmente e verifique a vista
  «Cobertura e fontes».
- Indicadores territoriais usam fronteiras simplificadas (~100 m): paragens
  junto a limites podem cair na entidade vizinha. Subáreas insulares são
  atribuídas por caixa geográfica aproximada.
- mobilityDCAT-AP: verificação interna de presença, sem validação SHACL
  oficial; perfil NeTEx: minuta não oficial, sem execução das regras
  Schematron do EPIP.
