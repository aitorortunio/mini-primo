const caja = document.querySelector(".telefono");
const lista = document.getElementById("mensajes");
const formulario = document.getElementById("envio");
const error = document.getElementById("error");
let enviando = false;
let ultimaVista = "";

function burbuja(m) {
  const div = document.createElement("div");
  div.className = "burbuja " + m.rol;
  if (m.rol === "operador") div.append(Object.assign(document.createElement("small"), { textContent: "Persona del equipo" }));
  if (m.foto) div.append(Object.assign(document.createElement("img"), { src: "/fotos/" + m.foto, alt: "Foto enviada" }));
  // textContent (y no innerHTML) para que un mensaje nunca se interprete como código.
  div.append(Object.assign(document.createElement("span"), { textContent: m.texto || "" }));
  div.append(Object.assign(document.createElement("time"), { textContent: m.hora }));
  return div;
}

function mostrar(datos) {
  const vista = JSON.stringify(datos);
  if (vista === ultimaVista) return;
  ultimaVista = vista;
  lista.replaceChildren(...datos.mensajes.map(burbuja));
  document.getElementById("estado").textContent =
    { bot: "asistente virtual", humano: "te atiende una persona", cerrada: "conversación cerrada" }[datos.estado];
  lista.scrollTop = lista.scrollHeight;
}

async function actualizar() {
  if (enviando) return;
  const r = await fetch(caja.dataset.url);
  const datos = await r.json();
  if (r.ok && !enviando) mostrar(datos);
}

formulario.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (enviando) return;
  const cuerpo = new FormData(formulario);
  const texto = cuerpo.get("texto").trim();
  const foto = cuerpo.get("foto");
  if (!foto.size) cuerpo.delete("foto");
  if (!texto && !foto.size) return;

  enviando = true;
  error.hidden = true;
  formulario.querySelector("button").disabled = true;
  const provisorio = burbuja({ rol: "asegurado", texto: texto || "📷 Foto", hora: "" });
  const escribiendo = burbuja({ rol: "agente", texto: "escribiendo…", hora: "" });
  lista.append(provisorio, escribiendo);
  lista.scrollTop = lista.scrollHeight;
  try {
    const r = await fetch(caja.dataset.url + "/mensajes", { method: "POST", body: cuerpo });
    const datos = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(datos.error || "No se pudo enviar el mensaje. Probá de nuevo.");
    formulario.reset();
    mostrar(datos);
  } catch (e) {
    provisorio.remove();
    error.textContent = e.message;
    error.hidden = false;
  } finally {
    escribiendo.remove();
    enviando = false;
    formulario.querySelector("button").disabled = false;
    formulario.texto.focus();
  }
});

document.querySelector("input[type=file]").addEventListener("change", (e) => {
  const archivo = e.target.files[0];
  formulario.texto.placeholder = archivo ? "📷 " + archivo.name : "Escribí un mensaje";
});
formulario.addEventListener("reset", () => { formulario.texto.placeholder = "Escribí un mensaje"; });

actualizar();
setInterval(() => actualizar().catch(() => {}), 3000); // trae las respuestas del operador
