# mini-primo

Agente de cobranza por chat para contratos chicos (de 1 a 10 cápitas) de una ART.
Le escribe al asegurado estilo WhatsApp y lo ayuda a regularizar la deuda: pagar el total y
mandar el comprobante, armar un plan de cuotas o comprometer una fecha. Si el caso se sale
de lo normal, se lo pasa a una persona.

> **La idea central:** el modelo conversa y elige qué herramienta usar, pero **nunca calcula
> ni inventa montos**. Las reglas de negocio son código Python testeable, no texto en un prompt.

Todos los datos son sintéticos.

## El problema

Cobrar contratos chicos a mano no conviene: cada llamada cuesta más de lo que se recupera.
Automatizarlo con un LLM tiene dos riesgos: que **invente** (un monto, una quita, un plan que
no existe) y que **no sepa cuándo parar** (un accidente laboral, un asegurado que amenaza con un
abogado). mini-primo está diseñado alrededor de esos dos riesgos.

## Cómo correrlo

Requisitos: Python 3.12, Docker y una API key de Anthropic.

```bash
docker compose up -d                                   # Postgres en localhost:5432
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                                   # y completar ANTHROPIC_API_KEY
.venv/bin/python -m mini_primo.migrar                  # crea las tablas
.venv/bin/python -m mini_primo.ingesta.generar_csv     # export sucio y sintético
.venv/bin/python -m mini_primo.ingesta.cargar data/export_core.csv
.venv/bin/python -m mini_primo.web.app                 # http://localhost:5001
```

| Pantalla | Para qué |
|---|---|
| `/` | Elegir un contrato y simular el chat del asegurado |
| `/operador` | Cola de casos escalados, con la traza de cada paso del agente |
| `/metricas` | % resuelto sin una persona, monto recuperado, escalamientos por motivo, costo |

Otros comandos útiles:

```bash
.venv/bin/pytest -q                                          # 158 tests, sin red ni costo
.venv/bin/python -m evals.correr                             # 20 evals con Claude real (~US$ 0,65)
.venv/bin/python -m mini_primo.demo.sembrar                  # 10 conversaciones reales para la demo
.venv/bin/python -m mini_primo.demo.generar_comprobantes 500003   # fotos de comprobantes de prueba
```

## Arquitectura

```
CSV sucio ──► Ingesta ──► PostgreSQL ◄── Reglas (Python puro)
                              ▲                ▲
                              │                │
Asegurado ──► Web (Flask) ──► Loop del agente ──► Claude (API de Anthropic)
                              │
Operador  ◄── Cola de casos ◄─┘ (escalamientos + traza de cada paso)
```

| Carpeta | Qué hay |
|---|---|
| `migrations/` | Schema en SQL numerado. Restricciones en la base: un plan vigente por contrato, un nº de operación usado una sola vez |
| `mini_primo/ingesta/` | Normaliza el export (CUIT, montos `1.234,56`, fechas), resuelve conflictos y registra cada rechazo con su motivo |
| `mini_primo/reglas/` | Plan de pago, validación de comprobantes y promesas. Funciones puras: sin base, sin LLM, sin reloj |
| `mini_primo/agente/` | Loop, herramientas, lectura de imágenes, control de montos, prompt y traza |
| `mini_primo/web/` | Chat, cola del operador y métricas. HTML y un poco de JavaScript, sin frameworks |
| `config/aseguradoras/` | Topes, tasas y cuenta de cobro de cada aseguradora |
| `tests/` | Tests deterministas con un Claude falso |
| `evals/` | Evals con Claude real |

Stack: Python 3.12, Flask, PostgreSQL, psycopg2 con SQL explícito (sin ORM), SDK oficial de
Anthropic. Sin LangChain ni frameworks de agentes.

## Recorrido de un mensaje

1. El asegurado escribe y el mensaje se guarda antes de llamar al modelo: si algo falla, no se pierde.
2. Un lock por conversación (`pg_advisory_lock`) evita que dos mensajes simultáneos se pisen.
3. `loop.py` le manda a Claude las instrucciones, la conversación y 5 herramientas:

   | Herramienta | Qué hace el código |
   |---|---|
   | `consultar_deuda` | Verifica el CUIT; si no coincide, escala. Devuelve deuda y planes posibles |
   | `generar_plan_de_pago` | Primero **propone**; solo activa con `confirmado: true` después de un "sí" del asegurado |
   | `leer_comprobante` | Claude extrae los datos de la foto; **el código decide** si es válido |
   | `registrar_promesa_de_pago` | Hasta 7 días adelante |
   | `escalar_a_humano` | Pasa el caso a la cola con motivo y resumen |

4. Si Claude pide una herramienta, la ejecuta el código y le devuelve el resultado. Se repite
   hasta que responde con texto, con un máximo de 8 vueltas.
5. **Control de montos:** antes de enviar la respuesta, el código busca cada `$` del texto en los
   resultados de las herramientas. Si hay un monto sin respaldo, le pide a Claude una corrección;
   si vuelve a pasar, escala.
6. Cada llamada al modelo y cada herramienta queda en `agent_steps`: entrada, salida, tokens y duración.

## Reglas de negocio (en código)

- **Plan:** de 2 a 6 cuotas. Hasta 3, sin interés. De 4 a 6, total = deuda × (1 + 0,03 × n).
  Cuota mínima de $ 20.000. Una deuda de más de $ 2.000.000 se escala. La primera cuota vence a
  los 7 días y las demás, mes a mes.
- **Comprobante:** el monto coincide con el total o con una cuota (±0,5%); la fecha no es futura
  ni de más de 30 días; el nº de operación no fue usado; el destino es la cuenta de la ART.
  Si es válido, queda como **pago informado**: la acreditación se confirma después. Una foto
  ilegible se pide de nuevo una vez y la segunda se escala.
- **Se escala** por enojo, acción legal, siniestros o cobertura, pedidos fuera de reglas
  (quitas, 12 cuotas), datos que no coinciden, comprobantes inválidos o errores técnicos.

## Decisiones y trade-offs

| Decisión | Por qué | Lo que cuesta |
|---|---|---|
| Reglas en código y no en el prompt | Testeables, auditables y no negociables por el usuario | Cada regla nueva es un cambio de código y no "una línea en el prompt" |
| Loop escrito a mano | Se puede explicar línea por línea; permite controles propios (montos, tope de vueltas, escalar ante cualquier error) | Más código propio que mantener |
| Herramientas que devuelven `que_hacer` | El código le dice al modelo cómo seguir ("ofrecé las opciones; si insiste, escalá"): el prompt queda corto | Mensajes de error más largos |
| Proponer antes de activar | Ningún plan queda vigente sin un "sí" explícito en un turno posterior | Un turno más en la conversación |
| Visión solo para extraer | El modelo lee la foto con salida estructurada y el código valida | Depende de la calidad de la lectura; por eso se pide otra foto y después se escala |
| La base es la fuente de verdad | Entre turnos al modelo solo le llega el texto; los montos se vuelven a consultar | Una consulta más por turno |
| Ante la duda, escalar | Un error nunca le llega al asegurado como error; lo atiende una persona | Más carga para el operador |
| "Pago informado", no "cobrado" | Sin conciliación bancaria no se puede afirmar que la plata llegó | La métrica de recuperado es optimista hasta conciliar |
| SQL explícito, sin ORM | Se ve exactamente qué se consulta; las restricciones críticas viven en la base | Más SQL a mano |
| Modelo y esfuerzo por variables de entorno | Cambiar de modelo y medir con las evals no requiere tocar código | – |

## Tests y evals

- **Tests (`tests/`, 158):** prueban *nuestro código*. Usan el SDK real de Anthropic con un
  transporte HTTP falso que devuelve respuestas guionadas. Cubren reglas, ingesta, herramientas,
  loop, web y métricas. Son gratis y deterministas. Cada proceso usa su propia base descartable,
  así que se pueden correr en paralelo.
- **Evals (`evals/`, 20 casos):** prueban *al modelo*. Corren conversaciones con Claude real y
  verifican qué herramientas llamó, cuáles **no**, si escaló por el motivo correcto y cómo quedó
  la base (plan vigente, pago informado, promesa). Incluyen: paga todo; pide 6 cuotas cuando no
  corresponde; comprobante de otro monto; foto borrosa una y dos veces; nº de operación repetido;
  siniestro; enojo; abogado; CUIT ajeno; alguien que se hace pasar por la ART y pide un descuento.
  Con `--veces 3` se mide cuánto varía el modelo entre corridas.

Última corrida (`claude-opus-5-5`, esfuerzo `low`): **20/20**, unos US$ 0,65 y 20 segundos en
paralelo; entre 1 y 13 segundos por conversación.

## Qué haría distinto en producción

- **Canal real:** WhatsApp Business API con webhooks, procesando cada mensaje en una cola de
  trabajos y no dentro del pedido HTTP. Reintentos idempotentes por id de mensaje.
- **Conciliación bancaria:** cruzar los pagos informados con los movimientos del banco para
  pasar de "informado" a "cobrado", y medir cuánto de lo informado se acredita de verdad.
- **Operadores:** login, roles, asignación de casos y auditoría de lo que hace cada uno.
- **Evals en CI:** correrlas en cada cambio de prompt, herramientas o modelo, con un umbral
  mínimo; sumar casos a partir de conversaciones reales que salieron mal.
- **Contacto proactivo:** campañas que inicien la conversación, con horarios permitidos y
  límites de frecuencia.
- **Privacidad:** retención acotada de fotos y conversaciones; enmascarar CUIT y datos personales
  en las trazas que se usen para analizar.
- **Observabilidad:** alertas por tasa de escalamiento, errores técnicos, latencia y costo por
  conversación.
- **Varias aseguradoras:** la configuración ya está separada por aseguradora; faltaría aislar
  datos y prompts por cliente.
