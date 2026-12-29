CREATE TABLE aseguradoras (
    id      TEXT PRIMARY KEY,              -- 'demo_art' = nombre del TOML
    nombre  TEXT NOT NULL
);

-- ---------- Ingesta ----------
CREATE TABLE ingestas (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    aseguradora_id    TEXT NOT NULL REFERENCES aseguradoras,
    archivo           TEXT NOT NULL,
    sha256            TEXT NOT NULL,
    filas_total       INT NOT NULL,
    filas_ok          INT NOT NULL,
    filas_rechazadas  INT NOT NULL,
    creado_en         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (aseguradora_id, sha256),       -- no cargar dos veces el mismo archivo
    CHECK (filas_total = filas_ok + filas_rechazadas)
);

CREATE TABLE rechazos_ingesta (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ingesta_id  BIGINT NOT NULL REFERENCES ingestas,
    tipo        TEXT NOT NULL CHECK (tipo IN ('rechazo', 'aviso')),
                                           -- aviso = la fila se cargó, pero algo no cerraba
    nro_fila    INT NOT NULL,              -- línea del archivo (el encabezado es la 1)
    fila_cruda  TEXT NOT NULL,             -- tal cual vino
    motivo      TEXT NOT NULL,             -- código: 'cuit_invalido', 'monto_invalido'...
    detalle     TEXT
);
CREATE INDEX ON rechazos_ingesta (ingesta_id);

-- ---------- Cartera ----------
CREATE TABLE asegurados (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    aseguradora_id  TEXT NOT NULL REFERENCES aseguradoras,
    cuit            TEXT NOT NULL CHECK (cuit ~ '^[0-9]{11}$'),
    razon_social    TEXT NOT NULL,
    telefono        TEXT,
    email           TEXT,
    UNIQUE (aseguradora_id, cuit)
);

CREATE TABLE contratos (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    aseguradora_id  TEXT NOT NULL REFERENCES aseguradoras,
    asegurado_id    BIGINT NOT NULL REFERENCES asegurados,
    nro_contrato    TEXT NOT NULL,
    capitas         INT NOT NULL CHECK (capitas > 0),
    UNIQUE (aseguradora_id, nro_contrato)
);

-- ---------- Conversaciones ----------
CREATE TABLE conversaciones (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    contrato_id  BIGINT NOT NULL REFERENCES contratos,
    estado       TEXT NOT NULL DEFAULT 'bot'
                 CHECK (estado IN ('bot', 'humano', 'cerrada')),
    creado_en    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE mensajes (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversacion_id  BIGINT NOT NULL REFERENCES conversaciones,
    rol              TEXT NOT NULL CHECK (rol IN ('asegurado', 'agente', 'operador')),
    texto            TEXT,
    adjunto_path     TEXT,
    creado_en        TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (texto IS NOT NULL OR adjunto_path IS NOT NULL)
);
CREATE INDEX ON mensajes (conversacion_id, id);

-- ---------- Cobranza ----------
CREATE TABLE planes_de_pago (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    contrato_id      BIGINT NOT NULL REFERENCES contratos,
    conversacion_id  BIGINT REFERENCES conversaciones,
    deuda_base       NUMERIC(14,2) NOT NULL CHECK (deuda_base > 0),
    cant_cuotas      INT NOT NULL,
    tasa_mensual     NUMERIC(6,4) NOT NULL,   -- la vigente al crearlo
    total            NUMERIC(14,2) NOT NULL,
    estado           TEXT NOT NULL DEFAULT 'propuesto'
                     CHECK (estado IN ('propuesto', 'vigente', 'cumplido', 'cancelado')),
    creado_en        TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Como máximo un plan vigente por contrato
CREATE UNIQUE INDEX ON planes_de_pago (contrato_id) WHERE estado = 'vigente';

CREATE TABLE cuotas (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plan_id      BIGINT NOT NULL REFERENCES planes_de_pago,
    numero       INT NOT NULL,
    importe      NUMERIC(14,2) NOT NULL CHECK (importe > 0),
    vencimiento  DATE NOT NULL,
    estado       TEXT NOT NULL DEFAULT 'pendiente'
                 CHECK (estado IN ('pendiente', 'pago_informado')),
    UNIQUE (plan_id, numero)
);

CREATE TABLE deudas (
    id           BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    contrato_id  BIGINT NOT NULL REFERENCES contratos,
    periodo      DATE NOT NULL CHECK (EXTRACT(DAY FROM periodo) = 1),
    importe      NUMERIC(14,2) NOT NULL CHECK (importe > 0),
    vencimiento  DATE NOT NULL,
    plan_id      BIGINT REFERENCES planes_de_pago,
    estado       TEXT NOT NULL DEFAULT 'pendiente'
                 CHECK (estado IN ('pendiente', 'en_plan', 'pago_informado')),
    CHECK (estado <> 'en_plan' OR plan_id IS NOT NULL),
    UNIQUE (contrato_id, periodo)
);

CREATE TABLE comprobantes (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    aseguradora_id  TEXT NOT NULL REFERENCES aseguradoras,
    contrato_id     BIGINT NOT NULL REFERENCES contratos,
    mensaje_id      BIGINT NOT NULL REFERENCES mensajes,
    extraccion      JSONB NOT NULL,        -- lo que leyó el modelo, sin tocar
    monto           NUMERIC(14,2),         -- lo que parseó nuestro código
    fecha           DATE,
    nro_operacion   TEXT,
    estado          TEXT NOT NULL CHECK (estado IN ('validado', 'rechazado', 'ilegible')),
    motivos         TEXT[] NOT NULL DEFAULT '{}',
    cuota_id        BIGINT REFERENCES cuotas,  -- NULL = pagó el total
    creado_en       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (estado <> 'validado'
           OR (monto IS NOT NULL AND fecha IS NOT NULL AND nro_operacion IS NOT NULL))
);
-- Un número de operación se usa una sola vez, aunque lleguen dos en paralelo
CREATE UNIQUE INDEX ON comprobantes (aseguradora_id, nro_operacion)
    WHERE estado = 'validado';

CREATE TABLE promesas_de_pago (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    contrato_id      BIGINT NOT NULL REFERENCES contratos,
    conversacion_id  BIGINT NOT NULL REFERENCES conversaciones,
    fecha_prometida  DATE NOT NULL,
    monto            NUMERIC(14,2) NOT NULL CHECK (monto > 0),
    creado_en        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------- Humano en el loop y trazabilidad ----------
CREATE TABLE escalamientos (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversacion_id  BIGINT NOT NULL REFERENCES conversaciones,
    motivo           TEXT NOT NULL CHECK (motivo IN (
                       'enojo', 'accion_legal', 'fuera_de_reglas', 'deuda_supera_tope',
                       'comprobante_invalido', 'comprobante_ilegible',
                       'siniestro_o_cobertura', 'datos_no_coinciden', 'error_tecnico')),
    resumen          TEXT NOT NULL,        -- contexto para el operador
    estado           TEXT NOT NULL DEFAULT 'pendiente'
                     CHECK (estado IN ('pendiente', 'resuelto')),
    creado_en        TIMESTAMPTZ NOT NULL DEFAULT now(),
    resuelto_en      TIMESTAMPTZ
);
CREATE UNIQUE INDEX ON escalamientos (conversacion_id) WHERE estado = 'pendiente';

CREATE TABLE agent_steps (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    conversacion_id  BIGINT NOT NULL REFERENCES conversaciones,
    mensaje_id       BIGINT NOT NULL REFERENCES mensajes,  -- el que disparó el turno
    nro_paso         INT NOT NULL,
    tipo             TEXT NOT NULL CHECK (tipo IN ('llm', 'herramienta', 'error')),
    herramienta      TEXT,
    entrada          JSONB,
    salida           JSONB,
    modelo           TEXT,
    tokens_entrada   INT,
    tokens_salida    INT,
    duracion_ms      INT,
    creado_en        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (mensaje_id, nro_paso)
);
