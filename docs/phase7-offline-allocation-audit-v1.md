# Phase 7 — Flujo offline de propuesta, riesgo y auditoría

El propietario autorizó este incremento con fixtures sintéticas. El punto
de entrada es `run_offline_allocation(OfflineAllocationFixture)`. Reutiliza
`SyntheticAllocationRequest`, `AllocationResult`, `AllocationProposal`,
`QuantitativeRiskContext`, `RiskLimits` y `QuantitativeRiskDecision`.

El coordinador valida versiones y procedencia declarada. Comprueba que ambos
MVP reciben el mismo cutoff, cartera y universo, y que coinciden las cifras
de efectivo cuando ambas están declaradas. El snapshot de riesgo debe estar
disponible al cutoff y conservar una vigencia explícita con fin exclusivo.
Sus fechas de disponibilidad y expiración pueden diferir de las
del snapshot de optimización porque cubren medidas adicionales. La coherencia
se refiere al mismo estado de cartera y al mismo instante de decisión.
El optimizador comprueba la disponibilidad de su cartera y forecasts.

Una incoherencia temporal o de contexto produce `input_rejected`. Un request
estructuralmente inválido, por ejemplo sin un cutoff obligatorio o con versión
desconocida, produce un error de validación de esquema. Si el optimizador
termina sin propuesta, el registro `no_proposal` guarda sus motivos y Risk
Manager queda sin invocar. Con propuesta, `risk_audited` guarda la decisión
íntegra. Si faltan medidas económicas o efectivo en el contexto de riesgo,
Risk Manager conserva esa ausencia y decide según su propia política.

Con AAA al 10 % y efectivo al 90 %, el resultado es `APPROVE` si hay
medidas suficientes y el tope de riesgo es 10 %. Si este tope es 7 %,
`REDUCE` conserva la propuesta y registra 7 % en AAA y 93 % en efectivo.
Si falta el riesgo de evento de AAA, queda `BLOCK` con su motivo. Pedir
20 % de exposición con un máximo de 10 % genera `infeasible` y no se
evalúa en riesgo.

La evidencia `offline-allocation-audit-v1` registra inputs efectivos, políticas,
validaciones, resultados y vínculos. Usa SHA-256 sobre JSON con claves ordenadas
y separadores compactos, según la convención de ambos MVP. Ordena universo,
forecasts y posiciones por instrumento antes de evaluar. Los hashes cubren
el conjunto de entradas, la propuesta cuando existe y el resultado final.
Se preservan los hashes propios de optimización y riesgo.
`verify_fingerprints()` permite detectar cambios respecto de los digests
registrados, y repetir la llamada con la fixture reproduce la decisión.

Este registro vive en memoria y puede serializarse como JSON. El contrato
histórico `DecisionAuditRecord` es por ticker y `AuditLogger` escribe JSONL.
El coordinador utiliza su propio registro de alcance cartera, sin persistencia
automática ni una cadena de auditoría inmutable. Un hash no acredita identidad,
custodia ni autorización de ejecución.

El próximo incremento independiente recomendado es diseñar el almacenamiento
local de expedientes sintéticos auditados, con replay tras reinicio y pruebas
de recuperación ante escritura incompleta, sujeto a autorización separada.
Phase 7 sigue incompleta. La autoridad de riesgo sigue regida por
[ADR-004](decisions/ADR-004-risk-manager-authority.md).
