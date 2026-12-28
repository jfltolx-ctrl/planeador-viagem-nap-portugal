# Minuta v0.1 — Perfil NeTEx português (proposta independente)

> **Estado:** proposta independente e **não oficial**, preparada a partir do
> EPIP (European Passenger Information Profile, CEN/TS 16614-4) e dos campos
> realmente presentes nos feeds GTFS integrados neste planeador. Não é um
> perfil do IMT nem substitui o trabalho nacional existente: o inventário
> DATA4PT já lista Portugal (PT) como «Specified and in use». Esta minuta
> serve como base de discussão e de mapeamento GTFS→NeTEx, não como norma.

## Âmbito

Dados planeados (static) de transporte público de passageiros em Portugal:
rede, paragens, linhas, percursos, horários, dias de operação e destinos.
Fora de âmbito nesta versão: tarifas (FareFrame), tempo real (SIRI),
acessibilidade detalhada e ocupação.

## Frames e cardinalidade (resumo)

| Frame | Conteúdo | Cardinalidade |
|---|---|---|
| ResourceFrame | Codespaces, organizações (operadores/autoridades), tipos de veículo | Obrigatório |
| SiteFrame | StopPlace/Quay, TopographicPlace (município quando conhecido) | Obrigatório |
| ServiceFrame | Line, Route, JourneyPattern, DestinationDisplay, ScheduledStopPoint | Obrigatório |
| TimetableFrame | ServiceJourney, TimetabledPassingTime, DayType/OperatingDay | Obrigatório |
| ServiceCalendarFrame | Calendário de operação | Recomendado |
| FareFrame | Tarifas | Opcional (v0.2+) |

## Regras principais

- **Codespaces:** um por fornecedor registado no NAP, ex. `PT-NAP-<id>`
  (ex.: `PT-NAP-10217` para a Carris); identificadores estáveis entre
  publicações, nunca reutilizados para outra entidade.
- **StopPlace:** Name e Centroid (lat/lon WGS84) obrigatórios; TransportMode
  derivado das linhas que servem a paragem; TopographicPlace apenas quando o
  município consta da fonte (não inventar).
- **Line:** ShortName obrigatório quando existe na fonte; Name (longo)
  recomendado; TransportMode e OperatorRef obrigatórios.
- **ServiceJourney:** JourneyPatternRef, DayTypeRefs e TimetabledPassingTime
  obrigatórios; DestinationDisplay recomendado (nem todas as viagens GTFS
  trazem headsign).
- **Restrições de embarque/desembarque:** mapear `pickup_type`/`drop_off_type`
  do GTFS para `ForAlighting`/`ForBoarding` quando diferentes de 0.
- **Validade:** PublicationDelivery com janela de validade do feed
  (feed_info) sempre que conhecida.

## Evidência nos dados atuais (sincronização de 2026-12-28, 14 redes)

Valores observados no protótipo em produção; regeneráveis em
`/api/interoperability` de qualquer instalação sincronizada:

- Paragens com coordenadas: 37.716/37.716; com modos derivados: 37.716.
- Paragens com município na fonte: 12.907/37.716 (34%) → TopographicPlace
  fica **recomendado**, não obrigatório, nesta versão.
- Linhas com nome curto: 3.154/3.161; com nome longo: 2.778/3.161.
- Viagens com destino indicado: 84.506/117.162 (72%) → DestinationDisplay
  **recomendado**.
- Horários com restrição de embarque/desembarque: 30.427/3.997.930.

## Mapeamento GTFS → NeTEx (essencial)

| GTFS | NeTEx |
|---|---|
| agency | Operator (ResourceFrame) |
| stops.stop_id/name/lat/lon | StopPlace + Quay / Centroid |
| routes.route_short_name/long_name | Line/ShortName, Line/Name |
| trips + stop_times (sequência) | JourneyPattern + ScheduledStopPoint |
| trips.trip_headsign | DestinationDisplay |
| calendar + calendar_dates | DayType / OperatingDay, ServiceCalendar |
| stop_times.arrival/departure_time | TimetabledPassingTime |
| pickup_type/drop_off_type | ForBoarding/ForAlighting |
| feed_info.feed_start/end_date | ValidityConditions da publicação |

## Qualidade e validação

- Validar contra o XSD NeTEx v1.1 (Publication) e, quando aplicável, as
  regras Schematron do EPIP. **Limite conhecido:** nesta minuta as regras
  Schematron do EPIP não foram executadas; o exemplo mínimo em
  `exemplo-netex-pt.xml` é bem-formado e segue a estrutura EPIP, mas deve ser
  validado antes de qualquer uso operacional.
- Regras de qualidade propostas: coordenadas dentro de Portugal
  (continente/ilhas), horários monotonicamente crescentes por viagem,
  referências resolvidas dentro da publicação, códigos únicos por codespace.

## Lacunas face aos dados atuais

- Município em falta em ~66% das paragens; destino em falta em ~28% das
  viagens; tarifas ausentes dos feeds integrados; acessibilidade
  (wheelchair_boarding) irregular entre fornecedores.
- Açores sem GTFS aberto integrado: o perfil aplica-se quando existirem
  dados; a ausência no planeador é lacuna de dados, não de transporte.
