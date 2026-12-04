# Especificación funcional actual

## Objetivo y alcance

El proyecto establece la base de un sistema multiagente para análisis y gestión táctica de inversiones de corto/medio plazo. Combinará información cuantitativa y análisis de IA con predicción, construcción de cartera, control de riesgo, backtesting y ejecución progresivamente habilitada.

La versión 1 cubre aproximadamente 100 acciones líquidas de Estados Unidos. Opera conceptualmente con frecuencia diaria, horizonte predictivo principal de 10 días bursátiles y estrategia Long + Cash. Crypto no pertenece a V1; una expansión futura deberá mantener datos y modelos predictivos separados de equities.

## Convenciones operativas

- Decisión: después del cierre del mercado estadounidense.
- Ejecución simulada: apertura de la siguiente sesión bursátil.
- Posiciones máximas: 10–15; la configuración actual fija 15.
- Peso máximo por activo: 10%.
- Exposición máxima: 100%.
- Short selling: no permitido.
- Leverage: no permitido.
- Cash: permitido.
- Benchmark: SPY.

Los valores configurables viven en `config/settings.yaml`, `config/universe.yaml` y `config/risk_limits.yaml`.

## Datos y Feature Store

Toda observación externa puede conservar `observed_at`, `published_at`, `available_at` e `ingested_at`. Para una decisión solo son elegibles registros cuyo `available_at <= decision_time`. Esta condición es obligatoria en datasets históricos y backtests.

El Feature Store representa una fila por `ticker + decision_date`. Su almacenamiento inicial es Parquet y su capa de consulta DuckDB; no se usa PostgreSQL. `FeatureRow` define identificación, variables cuantitativas y estructuradas de agentes, categorías de régimen y targets opcionales.

Phase 1B añade `decision_time` explícito, fijado inicialmente a las 20:15 America/New_York. Los campos de mercado se llaman `split_adjusted_open/high/low/close/volume` y siempre representan la vista interna as-of; se eliminan nombres ambiguos asociados a `adjClose` del proveedor. Sector, industry y market cap permanecen NULL hasta disponer de fuentes históricas point-in-time.

El histórico raw comienza conceptualmente en 2009-01-01 y las filas de features en 2010-01-01, dejando warm-up real sin backfill. Las posiciones históricas usan `close / max_252 - 1`, `close / min_252 - 1` y percentil trailing con rank promedio para ties. `percentile_volatility_252d` posiciona la volatilidad de 20 sesiones actual dentro de 252 observaciones válidas de esa serie.

La elegibilidad informa disponibilidad de 20, 60, 120 y 252 observaciones. `history_count` cuenta para cada decisión todas las barras históricas válidas que ya estaban disponibles; no se reinicia por segmentos ni splits. `model_eligible` exige 252 sesiones previas —253 observaciones incluyendo la actual— y features esenciales completas, incluido benchmark. No constituye una señal de estrategia.

Las familias de features son: identificación; OHLCV; retornos; momentum; riesgo/volatilidad; tendencia técnica; volumen/liquidez; posición histórica; mercado/sector; News; Analyst; Earnings; Fundamental; Macro; y Event. La lista canónica está en `src/investment_system/data/schemas/features.py`.

### Market data de Phase 1A

Tiingo EOD es el proveedor principal inicial. Su adapter traduce nombres externos a `MarketBar`; ninguna otra capa conoce campos propios de Tiingo. La API key se obtiene de `TIINGO_API_KEY` y los tests usan transporte simulado.

Se conservan por separado OHLCV raw, corporate actions normalizadas y OHLCV ajustado exclusivamente por splits. La convención interna es `split_factor = acciones nuevas / acciones antiguas`: 2.0 representa 2:1 y 0.5 un reverse split 1:2. La fecha efectiva ya contiene precios post-split; solo las filas anteriores se ajustan. Precios históricos se dividen por el producto de splits aplicables y volumen se multiplica. Los dividendos permanecen como cash flows y no alteran precios ni volumen.

Hay dos representaciones: `split_adjusted_latest` persiste toda la historia en la base más reciente y no es point-in-time safe por sí sola; `build_split_adjusted_series_as_of()` construye la ventana válida para una decisión usando únicamente barras y acciones disponibles. Phase 1B deberá alimentar features con `split_adjusted_open/high/low/close/volume` provenientes de la vista as-of, nunca con `adj*` del proveedor.

Features como retornos, momentum, RSI, distancias relativas y ratios de volumen son invariantes ante un reescalado uniforme. ATR, MACD, sus señales y dollar volume son nominales. Se conservan ATR/MACD originales para interpretabilidad y se añaden `atr_pct`, `macd_pct`, `macd_signal_pct` y `macd_histogram_pct` para inputs invariantes a escala.

Como Tiingo EOD no aporta un timestamp histórico exacto de publicación por barra, `available_at` se deriva de `trading_date` y `providers.tiingo.assumed_eod_available_time` (20:00 America/New_York inicialmente). Es una hipótesis conservadora y configurable, distinta de `observed_at` (16:00 inicialmente). El cutoff conceptual de decisión es 20:15.

El upsert usa `ticker + trading_date + provider` para barras y `ticker + effective_date + action_type + provider` para acciones. Un overlap configurable reemplaza correcciones y la serie split-adjusted completa se reconstruye. El calendario XNYS proviene de `exchange-calendars`. El universo fijo de desarrollo no es point-in-time e introduce survivorship bias.

## Targets

- `target_return_5d`
- `target_return_10d`
- `target_return_20d`
- `target_positive_5d`
- `target_positive_10d`
- `target_positive_20d`
- `target_rank_5d`
- `target_rank_10d`
- `target_rank_20d`

El horizonte de referencia es 10 sesiones, pero regression, classification y ranking soportan simétricamente 5, 10 y 20. Los retornos son los targets primarios; positive y rank se derivan del retorno del mismo horizonte. Targets y features permanecen disjuntos y los targets no pueden participar en una decisión.

Targets se guardan en un dataset físico separado y usan una base latest-basis exclusivamente para que splits futuros dentro del horizonte no creen retornos falsos. Cada horizonte persiste su `target_end_date_hd`, la sesión bursátil exacta obtenida del calendario; si falta la barra de esa sesión, el label queda NULL y no salta a otra observación. Son price returns y no incorporan dividendos. Cada rank usa rank cross-sectional promedio del retorno correspondiente, normalizado a [0,1], y queda NULL si hay menos de 20 activos training-eligible en la fecha.

Phase 1D.1 añade integridad conservadora para corporate actions complejas. Los
eventos se persisten por separado y nunca modifican raw. Features contienen
flags point-in-time; labels contienen flags por horizonte cuando el futuro cruza
un evento excluido. El ranking ignora esos labels. `training_eligible` se calcula
solo al unir features y targets y permanece separado de `model_eligible`.

## Agentes

- **NewsAgent:** impacto, novedad, polaridad, tipo y horizonte de noticias.
- **AnalystAgent:** consenso, cambios, upgrades/downgrades, precios objetivo y revisiones; prioriza el cambio sobre el nivel absoluto.
- **EarningsAgent:** modos PRE_EARNINGS y POST_EARNINGS para expectativas, sorpresas, guidance, márgenes y sentiment.
- **FundamentalAgent:** separa crecimiento, rentabilidad, balance, valoración y momentum fundamental.
- **MacroAgent:** produce contexto global y regímenes de growth, inflation, rates, liquidity y risk.
- **EventAgent:** mide proximidad, impacto e incertidumbre de eventos; no recomienda compras o ventas.

Cada agente entrega simultáneamente una explicación humana y features estructuradas, junto con confianza, fuentes y timestamps. Actualmente todos son stubs sin búsquedas ni APIs.

## Noticias point-in-time — Phase 4A

Phase 4A implementa solamente Information Gathering. `news-schema-v1` separa
capturas raw inmutables de revisiones normalizadas y conserva identidad de
proveedor, hashes, timestamps UTC y lineage. En vivo, disponibilidad usa
`max(published_at, first_seen_at)`; en backfill, `published_at` solo puede actuar
como proxy no verificado, separado de la disponibilidad respaldada de la
revisión, bajo una política explícita. Cada consulta estricta aplica
`available_at <= decision_time`, selecciona primero la última revisión elegible
y después filtra sus etiquetas de ticker, sin reactivar revisiones obsoletas.
`direct_tickers` contiene solo etiquetas entregadas por el proveedor;
`request_tickers` conserva por separado el contexto de captura.

Finnhub company-news es un adapter opcional para el piloto reducido y requiere
`FINNHUB_API_KEY`. No se asume que sus timestamps de publicación prueben
disponibilidad histórica. Phase 4A no implementa clustering, entity resolution,
LLM, sentiment, features, entrenamiento ni conexiones a portfolio/risk/execution.

Phase 4B añade grupos editoriales, resolución de entidades y snapshots de eventos
deterministas. Conserva todas las fuentes/revisiones y usa un registry parcial
versionado con vigencia y disponibilidad propias. La consulta as-of construye
grupos solo con revisiones y evidencia elegibles, sin estabilizar identidades
con noticias futuras. La investigación retrospectiva queda explícitamente
marcada. El conjunto etiquetado sintético y el piloto local son diagnósticos de
infraestructura/calidad y requieren revisión externa, no evalúan alpha.

Phase 4B.1 prepara 36 pares reales para adjudicación humana independiente,
con campos vacíos y evidencia ciega separada del diagnóstico algorítmico.
Los pares utilizados posteriormente para mejorar el algoritmo deben pasar a
desarrollo y no conservar la denominación de evaluación independiente. Hasta
recibir etiquetas externas no se emiten métricas de calidad humana.

Phase 4B.2 introduce normalización editorial conservadora versionada v1.1;
v1 y sus snapshots siguen reproducibles. La adjudicación asistida por IA de
los 36 pares anteriores es material de desarrollo, no ground truth humano.
La muestra disjunta de 40 casos fue adjudicada con asistencia de ChatGPT:
37 diferentes, 1 shared_event y 2 inciertos, un FN de evento y cero FP
observados en casos concluyentes. No combinar con los 36 de 4B.1 (34 diferentes,
1 editorial, 1 incierto); ninguna revisión es ground truth humano independiente
ni estima métricas poblacionales. La regresión Apple sigue siendo desarrollo.

El cierre técnico autorizado registra 4B `completed_with_documented_limitations`,
4B.1 `completed_ai_assisted_semantic_review`, 4B.2 `completed_targeted_improvement`.
`news-groups-v1.1` es candidata conservadora opt-in, sin cambiar default/config v1.
Recall editorial/evento insuficientemente validado, positivos escasos, registry
parcial, disponibilidad histórica y restricciones de texto Finnhub condicionan
futuros contratos. Clusters no certifican exhaustividad; ticker/empresa/tema/fecha
no bastan, recopilaciones no se fusionan automáticamente con cada acontecimiento
y relaciones parciales no necesariamente justifican agrupación. Futura 4C deberá
admitir artículos individuales. En el cierre de 4B, Phase 4C quedó `not_started`.
No modifica PIT, targets, Phase 3 ni interpretación LLM; véase
`docs/phase4b-closure.md` y ADR-026. No se reescriben ADR-024/025 ni evidencias.

Una autorización posterior implementó inicialmente solo Phase 4C.1, estado histórico
`implemented_pending_external_review`: contratos de interpretación por revisión,
eventos múltiples, evidencia citada, desconocidos/abstenciones y consecuencias
económicas cualitativas, no retornos esperados ni señales. Preparación del contrato
LLM existente y validación/replay offline, sin proveedor real. Todas las salidas
simuladas/reconstruidas son experimentales y no operativas; cálculo actual no
puede declarar disponibilidad histórica. No modifica NewsAgent, Feature Store,
modelos ni Phase 4B. Protocolo externo separa desarrollo/calibración/evaluación
y no fabrica etiquetas humanas. Véanse ADR-027 y `docs/phase4c1-review.md`.
Una autorización posterior acepta 4C.1 como `completed_with_documented_limitations`
e implementa solo 4C.2 (`implemented_pending_external_review`): proveedor OpenAI
opt-in mediante router, transporte estructurado, validación posterior, presupuesto
durable por solicitud/corrida, costes desconocidos explícitos, caché/replay y
persistencia restringida con TTL. Sin modelo/precio universal ni fallback.
La CLI para una noticia está preparada, pero no se ejecuta en implementación.
La preparación posterior del primer smoke usa `gpt-5.6-luna`, perfil opt-in v2,
contabilidad separada de lecturas/escrituras de caché, un intento y US$0,05
como máximo. Preflight offline comparte transporte/reserva; preserva contratos
anteriores y bloquea tarifas caducadas o fuera de banda. Véanse ADR-029 y
`docs/phase4c2-smoke-preparation.md`. Esa preparación no ejecutó inferencia real.
ADR-030 permite bootstrap CLI explícito de `.env` desde la raíz del repositorio,
sin sobrescribir el entorno. Configuración e imports siguen libres de carga
de secrets; `--validate-only`, `--dry-run` y `--skip-download` no la realizan.
El primer smoke ejecutado posteriormente por el propietario quedó rechazado y
preservado como diagnóstico de desarrollo. 4C.2.1 añade selección textual exacta
v2 y offsets deterministas, mediante runtime v3 opt-in y ADR-031; todos los
validadores v1 siguen ejecutándose, sin ampliar fechas ni entity registry.
Estado `implemented_pending_external_review`, sin inferencia real en esta tarea.
Véase `docs/phase4c2-1-grounding-review.md`. 4C.2.2 (ADR-032) añade contrato
económico v3/runtime v4 opt-in: identidad no implica participación, productos no
heredan fabricante/ticker y contexto no se convierte en exposición confirmada.
Relaciones e impacto potencial requieren evidencia específica; ninguna
clasificación estima retornos. Estado `implemented_pending_external_review`;
véase `docs/phase4c2-2-economic-attribution-review.md`; 4C.3 continúa sin iniciar.
Se preservan protocolo 4C.1 y artefactos previos; ni TEST oficial ni comparaciones
reales se ejecutan. Véanse ADR-028 y `docs/phase4c2-review.md`.
4C.3 permanece `not_started`; interpretaciones experimentales no operativas,
sin Feature Store, modelos predictivos, portfolio, riesgo o ejecución.

## LLM y control de costos

P0 posterior de observabilidad añade sidecars opt-in de metadata diagnóstica
versionada, con retención independiente de 90 días y subcódigos emitidos al
validar. No cambia reglas, prompts, esquemas de interpretación ni TTL de
contenido; no completa retrospectivamente corridas antiguas. Véanse ADR-034 y
`docs/phase4c2-p0-diagnostic-sidecars.md`. Integración futura requiere un plan y
autorización nuevos; Phase 4C.3 sigue sin iniciar. ADR-035 prepara esa integración
con overlay/CLI explícitos, autorización v2 y manifest de IDs canónicos:
`nacho_evaluation_runner_p0_integrated_pending_authorization`. No renueva
precios/capacidades vencidos ni autoriza nuevas inferencias.

P1 prepara exclusivamente un borrador separado del prompt v4 y probes de contrato
offline: `phase4c2_p1_prompt_v4_proposed_pending_review`. ADR-036 está Proposed;
el prompt v3, runtime, validadores y perfil permanecen intactos. Véase
`docs/phase4c2-p1-prompt-validator-alignment.md`. No implica adherencia del LLM,
calidad semántica demostrada ni activación de Phase 4C.3.

La revisión posterior prepara draft2 separado y conserva draft1 y sus expectativas:
`phase4c2_p1_prompt_v4_draft2_pending_review`. Véase
`docs/phase4c2-p1-prompt-v4-draft2-review.md`; ninguna revisión está activada.

El diseño pareado v3/v4 draft2 queda `phase4c2_v3_v4_experiment_design_pending_review`:
propuesta de corpus nuevo, métricas y versiones en
`docs/phase4c2-v3-v4-experimental-protocol.md`. No crea un holdout congelado
ni soporte de ejecución del candidato; tampoco renueva el perfil o autoriza inferencias.

La preparación metodológica añade un instrumento y taller offline separado:
`docs/phase4c2-v3-v4-methodology-readiness.md`. Sin capacidad de revisión confirmada,
el experimento sigue no ejecutable; no se crean los 96 casos ni se activa v4.

`LLMRouter` selecciona proveedor/modelo por agente y tarea, usando `config/models.yaml`. Los clientes de OpenAI y Ollama son stubs deliberados. El pricing es configurable y no incluye precios reales hardcodeados.

Cada llamada puede registrar tokens, cache, costo estimado, latencia, estado, agente, tarea, ticker, análisis y trade. Se contemplan agregaciones diarias, mensuales, por agente, ticker, análisis y trade.

## Modelos previstos

`TargetSpec` selecciona task y horizonte sin interpretar nombres manualmente. Phase 3B implementa baselines simples: predictores ingenuos, OLS, Ridge, Logistic L2, momentum y scoring de ranking derivado de regresiones lineales. Phase 3C añade perfiles congelados de Random Forest, XGBoost y LightGBM para regresión, clasificación y rank directo, además de ranking derivado de predicted return. Phase 3D.1–3D.4 compara RF-Small 20d y Ridge alpha=100 mediante expanding-window causal y frecuencias congeladas, con purge dinámico antes de cada activación. Phase 3D.5 mantiene RF-Small y annual congelados y selecciona expanding frente a trailing-8y y trailing-5y bajo tolerancia IC 0.003. Phase 3D.6 define diez familias que particionan las 52 features y ejecuta ablations diagnósticas leave-one-family-out sin modificar la allowlist oficial. Phase 3D.7 congela `development-candidate-v1`; Phase 3E.1 congela métricas, umbrales, controles, snapshot y procedimiento one-shot. Phase 3E.2 ejecutó la evaluación oficial 2022–2026 y registró resultado automático `marginal`, causado por el worst-year IC 2022 bajo el piso congelado. Phase 3 está completa; el candidato no es production-ready ni está aprobado para trading, y TEST no puede reutilizarse para reoptimización.

## Cartera y riesgo

El optimizador futuro buscará maximizar retorno esperado menos penalizaciones por riesgo y costos de transacción, respetando Long + Cash, máximo de posiciones, peso por activo y ausencia de leverage. El [MVP offline](docs/phase7-portfolio-optimizer-offline-mvp-v1.md) maximiza el retorno de forecasts sintéticos con restricciones explícitas y entrega una propuesta cuya autorización corresponde a Risk Manager.

El Risk Manager es una autoridad separada que puede `APPROVE`, `REDUCE` o `BLOCK`.
El evaluador básico conserva sus reglas de long-only, número de posiciones,
peso y exposición. El [MVP offline opt-in](docs/phase7-risk-manager-offline-mvp-v1.md)
agrega reconciliación y controles de suficiencia y vigencia, efectivo mínimo,
drawdown, pérdida diaria, riesgo de evento y volatilidad cuando está configurada.
Utiliza un contexto tipado para fixtures sintéticas, independiente de noticias.

## Backtesting, paper trading y ejecución

Phase 2A.2 reproduce decisiones point-in-time después del cierre y fills en la
apertura siguiente. `HistoricalBacktestEngine` recibe `TargetAllocation` por
fecha, genera cantidades con el raw close disponible a las 20:15 ET y ejecuta
solo en el raw open de `next_session`. No contiene estrategia. Las ventas se
procesan antes que las compras y una compra se reduce si gap, slippage o comisión
superan el cash disponible; nunca se usa leverage.

Cada sesión procesa corporate actions complejas y splits antes del open, captura
el entitlement de dividendos, ejecuta fills pendientes en el open, valora al
close, acredita dividendos después del close y produce un snapshot final. Un open
ausente produce una ejecución `UNFILLED` con `missing_execution_open` y no se
arrastra. Para valoración, un close ausente puede usar el precio válido anterior
con marca stale; sin precio previo el run falla. Todos los precios de órdenes,
fills y snapshots son raw, nunca `adjusted_*`.

Splits con fracciones deshabilitadas conservan la parte entera y liquidan la
fracción como cash-in-lieu al raw open post-split, documentado como proxy. Tiingo
EOD `divCash` se interpreta como ex-date. La cantidad elegible se captura después
de splits efectivos y antes de fills de apertura; por eso ventas en ex-date
conservan el derecho y compras en ex-date no lo adquieren. El cash se acredita
tras el cierre como proxy conservador mientras payment date no esté disponible.
Una acción corporativa compleja no modelable sobre una posición mantenida
invalida el run. Allocation, order y fill poseen IDs deterministas enlazados.

Phase 2B.1 agrega treatments económicos revisados, tipados y versionados sin
relajar ese bloqueo por defecto. En spin-offs con due bills, `record_date` es la
fecha legal y `entitlement_date` observa la posición regular-way inmediatamente
antes de distribución, porque el engine no simula mercados ex-distribution ni
when-issued. MDLZ 2012 distribuye 1 KRFT por cada 3 acciones mantenidas al cierre
de 2012-10-01; KRFT es auxiliar, no invertible. ABT distribuye 1 ABBV por acción
mantenida al cierre de 2012-12-31 antes de la distribución de 2013-01-01; ABBV
puede ser simultáneamente security recibido y miembro normal de
`development_fixed`. Ambos securities distribuidos conservan basis no asignado
hasta una futura convención fiscal. TMUS 2013 aplica factor 0.5
y acredita USD 4.0491 por acción pre-split como `RECAPITALIZATION_CASH`. Los
treatments consumen las acciones genéricas equivalentes del proveedor para no
duplicarlas, emiten `CorporateActionTransformation`, usan solo raw prices para
valorar/ejecutar y nunca modifican la historia de precios. NAV sigue siendo la
fuente de performance; si falta basis, el total de trading P&L queda explícitamente
no disponible. Datos ausentes de un security distribuido invalidan el run.

Phase 2B.1.2 modela la distribución Google 2014 como la misma economía genérica
`parent remains + distributed security`: ownership regular-way de GOOGL se
observa al cierre de 2014-04-02 y genera 1 GOOG Class C por GOOGL Class A antes
del open siguiente. La lineage de Tiingo está restated según la instrucción de
Nasdaq: GOOGL contiene Class A histórica y GOOG comienza con Class C when-issued
el 2014-03-27. El pseudo-dividendo GOOGL se consume; no existe split del
proveedor. Ambas clases siguen siendo activos independientes del universo.

Phase 2B.1.3 generaliza esa economía a una distribución de uno o más securities
en un solo evento revisado. La historia Tiingo de `RTX` conserva el lineage de
UTC y no genera una venta/compra por rename. La posición padre permanece 1:1 y,
según ownership regular-way al cierre de 2020-04-02, recibe 1 CARR y 0.5 OTIS
antes del open de 2020-04-03. CARR y OTIS son auxiliares no invertibles, con
basis no asignado; el único pseudo-dividendo RTX de USD 40.58 se consume y no
hay split. El ratio 2.3348 corresponde exclusivamente a antiguos accionistas
RTN y no se aplica a este lineage.

El accounting usa costo promedio y excluye comisiones del costo unitario: el
`fill_price` determina average cost y la comisión reduce cash/NAV. Una venta
realiza `(fill_price - average_cost) × quantity - commission`; el P&L no realizado
es `(market_price - average_cost) × quantity`. No se implementan lotes fiscales
ni FIFO.

Phase 2A.3 transforma `BacktestResult` en `BacktestMetrics` sin modificar el
engine. NAV es la fuente de verdad de performance. CAGR usa días calendario y
365.25; volatilidad, Sharpe, Sortino y turnover anualizado usan 252 sesiones.
Sharpe asume risk-free 0. Sortino usa MAR 0 y la desviación downside RMS de
`min(return, 0)`. Maximum drawdown se reporta como retorno no positivo e incluye
peak, trough y recovery cuando existe.

Turnover diario es gross notional efectivamente ejecutado en la sesión dividido
por el NAV final de esa sesión; órdenes unfilled no participan. Comisiones y
slippage se reportan para auditoría, pero no se vuelven a descontar del NAV.
Dividendos y cash-in-lieu permanecen separados del trading P&L.

El benchmark de reporting simula SPY con el mismo capital y costos: decisión al
cierre de la primera sesión, compra al raw open siguiente, splits explícitos y
dividend entitlement post-split/pre-open. El cash se acredita post-close y se
reinvierte causalmente en el next open. No usa precios ajustados. Esta utilidad
interna permanece separada de `SpyBuyAndHoldStrategy`, aunque ambas comparten el
mismo constructor causal de allocations para evitar divergencias económicas.

Phase 2B implementa tres generadores deterministas de `TargetAllocation`:

- SPY buy-and-hold: 100% SPY desde la primera decisión, con reinversión causal de
  dividendos en la apertura siguiente y la misma economía que el benchmark.
- Equal-weight: rebalanceo diario entre todas las filas `model_eligible` del
  `development_fixed`, excluyendo SPY. No aplica max 15 posiciones ni 10% porque
  representa el universo naïve diversificado.
- Momentum: rebalanceo diario top 10 por `momentum_20d` descendente, desempate por
  ticker ascendente, 10% por activo y cash no redistribuido cuando hay menos de 10.

Las estrategias cross-sectional leen solo features de su `decision_date` y
validan su `decision_time`; no cargan targets, no imputan momentum faltante y no
reconstruyen features desde raw. El runner persiste reportes completos o fallos
diagnósticos, pero nunca presenta un run truncado como exitoso. Phase 2B no es
ML, no usa optimizer ni integra Risk Manager.

Paper trading corresponde a Phase 8. La ejecución real supervisada y una eventual ejecución automática corresponden a Phases 9 y 10. No existe conexión con brokers ni autorización para órdenes reales.

## Auditoría

Toda decisión futura debe poder reconstruirse mediante features usadas, versión del modelo, predicción, asignación propuesta, decisión de riesgo, acción final, outputs de agentes, fuentes y costo. `DecisionAuditRecord` y `AuditLogger` proporcionan el contrato y persistencia JSONL inicial.

El [flujo sintético de Phase 7](docs/phase7-offline-allocation-audit-v1.md)
registra en memoria las entradas, la propuesta, la evaluación de riesgo y sus
fingerprints a nivel de cartera.
