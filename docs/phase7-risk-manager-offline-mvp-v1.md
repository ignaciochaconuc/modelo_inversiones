# Phase 7 — Incremento offline del Risk Manager

Alcance autorizado por el propietario el 4 de diciembre de 2026. Este
incremento desarrolla la autoridad independiente de
[ADR-004](decisions/ADR-004-risk-manager-authority.md) mediante fixtures
sintéticas y mantiene pendiente la integración con cartera y ejecución.

`RiskManager.evaluate(proposal)` conserva el contrato anterior de validación
básica. El punto de entrada del MVP es `evaluate_mvp(proposal, context)`, que
emite una decisión auditable de política `quantitative-risk-policy-v1`.
El contexto versionado reutiliza `PortfolioState` y `AllocationProposal`.
Solo admite procedencia declarada `synthetic_fixture` con ID de fuente. Esa
declaración identifica el fixture y no autentica su origen.

El contexto contiene un snapshot de una sola moneda, con efectivo monetario,
marcas por instrumento (unidades y precio), universo elegible y medidas
explícitas. El esquema rechaza entradas estructuralmente inválidas antes de
evaluar. `portfolio.as_of` fecha la foto de cartera, `available_at` indica
cuándo quedó disponible el snapshot completo y `valid_until` es su expiración
exclusiva. Ambas deben venir del fixture. La foto debe preceder o coincidir con
la propuesta y el snapshot debe estar disponible al decidir. No se fija una
duración de vigencia por defecto. No se importan features ni se descubren
columnas. Drawdown, pérdida diaria y riesgo de evento son magnitudes de entrada
en fracción, y la volatilidad debe llegar en las mismas unidades que su límite.
El MVP compara estas magnitudes con los límites existentes y deja su cálculo,
ventana, fuente real y verificación de procedencia para un incremento posterior.

Se evalúan identidad, duplicados de posiciones o universo, pesos y efectivo,
coherencia de unidades y valoración, causalidad y vigencia, long-only sin
apalancamiento, número de posiciones, concentración, exposición, efectivo
mínimo, drawdown y pérdida diaria. Se exige riesgo de evento de cada posición
positiva propuesta, y volatilidad por posición cuando tiene un límite
configurado. Una cartera objetivo en efectivo carece de mediciones exigibles
por instrumento, pero conserva las comprobaciones de cartera. Las
infracciones de la propuesta se distinguen de medidas ausentes o caducadas.

Los pesos representan una asignación absoluta de capital. Las sumas usan los
decimales de los valores recibidos con aritmética racional exacta, sin tolerancia
económica nueva. Se exige que sumen uno con el efectivo. Los valores de
posición deben coincidir con unidades por precio, y sus ratios y el ratio de
efectivo, convertidos a float, deben coincidir con los pesos declarados.
Entradas redondeadas que no reconcilien se bloquean; cualquier futura política
de conciliación de datos reales requiere una decisión explícita.

La única reducción automática aplica el tope por posición ya existente y
devuelve el exceso al efectivo. Se comprueba exposición agregada y efectivo
mínimo sobre la asignación resultante. Un exceso agregado residual o un dato
requerido desconocido bloquean la aprobación. El resultado registra
comprobaciones, razones, propuesta, contexto, límites y un SHA-256 reproducible
de la decisión serializada. El hash identifica el contenido, sin acreditar una
autorización de ejecución.

Con los límites por defecto y medidas sintéticas suficientes, una propuesta
de 10 % en AAA y 90 % en efectivo obtiene `APPROVE`. Una de 20 % en AAA y
80 % en efectivo obtiene `REDUCE` a 10 % y 90 %. Si falta el riesgo de evento
de AAA, obtiene `BLOCK` con diagnóstico `unknown`.

Quedan pendientes la construcción PIT de medidas a partir de fuentes
autorizadas, política de antigüedad y conciliación para fuentes reales,
liquidez operativa, costes y verificación de capacidad de compra o venta.
El efectivo mínimo del MVP es un peso objetivo, no un cálculo de cash
disponible para fills. El siguiente incremento propuesto es un optimizador
determinista con forecasts sintéticos y una prueba de propuesta → riesgo →
auditoría, sujeto a autorización separada.
