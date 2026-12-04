# Congelamiento experimental de NewsAgent v3

El 4 de diciembre de 2026 el propietario autorizó pausar el desarrollo y la
evaluación de noticias y comenzar un incremento offline de riesgo en paralelo.
La designación documental es `news_agent_v3 = experimental_frozen_pending_validation`.
Describe el servicio experimental de interpretación económica v3. La clase
`NewsAgent` sigue siendo un stub.

Se conservan código, contratos, pruebas, versiones y evidencia consultable según
sus permisos y TTL. La pausa no renueva la retención. H01 está corregido y
cubierto por regresiones offline. La revisión técnica externa sigue sin
aprobación. H02 y los requisitos pendientes de ADR-032 requieren casos nuevos
adjudicados externamente. La validación semántica independiente, la comparación
v3/v4 y la calibración temporal integral quedan pendientes.

La integración operativa carece de implementación y autorización. El pipeline
principal debe excluir el intérprete, sus runners, su caché y sus resultados.
Los consumidores cuantitativos usan sus entradas permitidas explícitas.
Las interpretaciones experimentales no pueden alimentar features, forecasts,
señales, riesgo ni decisiones de inversión.

Phase 4C.2 sigue `implemented_pending_external_review` y Phase 4C.3
`not_started`. Se conservan `integral_pilot_completed=false`,
`semantic_truth=not_assessed` y `factual_timing_rehabilitated=false`.
Reactivar el trabajo requiere una autorización específica. Resolver H02
requiere verificar derechos, procedencia, elegibilidad y adjudicación antes de
solicitar otro dictamen. Cada futura ejecución conserva sus propios gates.

Fuentes: [ADR-032](decisions/ADR-032-economic-entity-attribution.md),
[ADR-041](decisions/ADR-041-bounded-assisted-development-review-closure.md),
[ADR-042](decisions/ADR-042-isolated-prospective-timing-pilot.md),
[H01](phase4c2-h01-exception-context-fix-v1.md) y
[matriz CMA](../evaluation/phase4c2_cma_real_panel_v1/candidate-matrix.md).
