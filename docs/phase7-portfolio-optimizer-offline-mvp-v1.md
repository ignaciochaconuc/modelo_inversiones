# Phase 7 — MVP offline del Portfolio Optimizer

El propietario autorizó un incremento de Phase 7 con forecasts y carteras
sintéticas. `SyntheticPortfolioOptimizer.optimize(request)` devuelve un
`AllocationResult` versionado. El contrato abstracto
`BasePortfolioOptimizer.optimize(forecasts, current)` conserva su firma.

La política experimental `synthetic-long-cash-return-v1` maximiza
`Σ(wᵢ × rᵢ)`, donde `wᵢ` es el peso sobre el NAV y `rᵢ` es el retorno
sintético en fracción para un horizonte común en sesiones. El efectivo ocupa
el residual y aporta cero al **objetivo de la fixture**. Riesgo viene
declarado en cada forecast y queda registrado para trazabilidad. Las
penalizaciones de riesgo y costes del objetivo futuro requieren una política
aprobada por separado.

El problema admite pesos no negativos, efectivo residual, un límite global
por posición, topes específicos opcionales, un máximo de posiciones, un máximo
de exposición y un mínimo de efectivo. Los límites llegan explícitamente del
llamador. Puede declararse una exposición objetivo exacta para ensayar
factibilidad en una fixture. En su ausencia solo se asigna a retornos positivos.
Un objetivo de exposición explícito puede obligar a incluir retornos
sintéticos cero o negativos.

El método asigna capital por retorno descendente. Los empates se resuelven
por identificador ascendente y el último peso puede ser parcial. Es óptimo
cuando el límite de posiciones no impide llenar el presupuesto con los
instrumentos mejor clasificados, o cuando sus topes positivos son uniformes.
La combinación de topes distintos y cardinalidad que requiere un solver
general devuelve un diagnóstico de política no soportada. Una exposición
objetivo superior a la capacidad, al límite agregado o incompatible con el
efectivo mínimo produce `infeasible`.

El contrato fija un universo explícito, forecasts versionados con procedencia
sintética declarada, estado inicial, efectivo monetario y tiempos de observación,
disponibilidad, decisión y expiración exclusiva. Comprueba unicidad, cobertura
completa, horizonte común y vigencia. Rechaza forecasts ausentes en vez de
asignarles retorno cero. Los valores monetarios comparten moneda. El NAV
procede del efectivo y de los valores de las posiciones, y debe concordar con
los pesos actuales. La propuesta reasigna ese NAV, con disponibilidad teórica
del capital liberado por ventas; no hay simulador de financiación intradía,
liquidez, costes, unidades de órdenes ni fills. La procedencia declarada por
el fixture no autentica una fuente real.

Los cálculos de presupuesto usan aritmética exacta a partir de los decimales
recibidos. Si pesos y efectivo no conservan esa identidad al pasar al contrato
float vigente, el resultado es `unrepresentable`. Un error de validación
estructural se rechaza al construir el request. Los demás errores de entrada
producen `invalid_input`. Estos estados y `infeasible` no contienen propuesta.

El resultado identifica política, objetivo, restricciones aplicadas y
vinculantes, inputs y versiones, diagnóstico y SHA-256. El hash cubre el
resultado sin el propio campo de hash, con JSON ordenado y listas de
instrumentos normalizadas para que su orden de llegada no lo altere.

En una fixture con retornos AAA 0,30, BBB 0,20 y CCC −0,10, tope individual
0,10 y máximo agregado 0,15, la propuesta es AAA 0,10, BBB 0,05 y efectivo
0,85. Una exposición exacta de 0,16 con los mismos límites es infactible.
Estas cifras ilustran el contrato, sin aportar evidencia empírica financiera.

El resultado factible contiene una `AllocationProposal` directamente
compatible con `RiskManager.evaluate_mvp`. El contexto cuantitativo de riesgo
sigue siendo independiente. La ausencia de riesgo de evento, por ejemplo,
puede producir `BLOCK` sobre una propuesta factible. El optimizador solo
recibe sus inputs tipados y conserva la autoridad de
[ADR-004](decisions/ADR-004-risk-manager-authority.md).

El siguiente incremento propuesto es una prueba offline de propuesta →
riesgo → auditoría, vinculada al fingerprint de la propuesta, a las medidas
PIT del contexto de riesgo y a la decisión emitida. La prueba deberá conservar
las propuestas rechazadas junto con sus motivos. El trabajo de Phase 7 sigue
incompleto y NewsAgent v3 permanece congelado experimentalmente.
