-- NULL = todavía no dio un CUIT que coincida: no se le informa ningún monto.
ALTER TABLE conversaciones ADD COLUMN verificada_en TIMESTAMPTZ;

-- Mensaje del asegurado que originó la propuesta. Sirve para exigir que la haya
-- visto (en una respuesta del agente) antes de confirmarla.
ALTER TABLE planes_de_pago ADD COLUMN mensaje_id BIGINT REFERENCES mensajes;
