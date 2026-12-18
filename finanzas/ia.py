# finanzas/ia.py
"""Compuerta central de IA con TOPE y MEDICIÓN de consumo por institución.

Todas las llamadas a IA deberían pasar por aquí para:
  1) revisar el tope mensual de la institución (puede_usar_ia),
  2) llamar a Gemini (principal) o Claude (respaldo, Haiku por costo),
  3) registrar el consumo (tokens + costo estimado en COP) para el panel y el tope.

Tolerante a fallos: si no hay credencial, se agotó la cuota o se superó el tope,
devuelve (False, mensaje) en vez de romper. Usa SIEMPRE la credencial de LA
institución (nunca una global), en línea con la regla multi-institución.
"""
import logging
import time
from decimal import Decimal

from django.db.models import F
from django.utils import timezone

from finanzas.institucion_credentials import (
    google_api_key as _google_api_key,
    claude_api_key as _claude_api_key,
)

logger = logging.getLogger(__name__)

# Modelo Gemini por defecto de toda la plataforma. Se cambia AQUÍ una sola vez.
# 'gemini-3.5-flash' es GA/estable (generación 3.x): calidad casi de Pro a costo
# y velocidad de Flash. Reemplaza a 'gemini-2.0-flash' (generación vieja) y a
# 'gemini-2.5-flash' (que Google apaga el 16-oct-2026).
_MODELO_GEMINI = 'gemini-3.5-flash'
# Respaldo si el modelo principal no estuviera disponible en la key de un colegio
# (aún GA). Evita que la IA se caiga por un cambio de modelo.
_MODELO_GEMINI_RESPALDO = 'gemini-2.0-flash'
# Claude solo es respaldo → Haiku 4.5 (el más económico).
_MODELO_CLAUDE = 'claude-haiku-4-5-20251001'

# Modelos viejos/descontinuados → se remapean al modelo por defecto en TODAS las
# llamadas (red de seguridad, aunque alguna vista pase el nombre viejo).
_MODELOS_GEMINI_REEMPLAZADOS = {
    'gemini-2.5-flash': _MODELO_GEMINI,
    'gemini-2.0-flash': _MODELO_GEMINI,   # generación vieja → sube al 3.x por defecto
    'gemini-1.5-flash': _MODELO_GEMINI,
    'gemini-1.5-pro': _MODELO_GEMINI,
}


def _es_error_modelo_no_disponible(exc):
    """True si la excepción indica que el MODELO no existe / no está disponible
    para esa key (para reintentar con el respaldo, no para otros errores)."""
    s = str(exc).lower()
    return any(t in s for t in (
        '404', 'not found', 'not supported', 'does not exist',
        'no longer available', 'is not available', 'not available for',
        'unknown model', 'invalid model',
    ))


def _es_error_transitorio(exc):
    """True si es un error TEMPORAL del servidor (sobrecarga/alta demanda), que
    conviene reintentar: 503 UNAVAILABLE, overloaded, 500 internal, etc. NO
    incluye cuota (429), que no se resuelve reintentando."""
    s = str(exc).lower()
    return any(t in s for t in (
        '503', 'unavailable', 'overloaded', 'high demand',
        '500', 'internal error', 'internalservererror', 'try again',
        'deadline', 'timeout',
    ))


def _gemini_generate(client, model, contents, config=None):
    """Genera con `model` de forma resiliente. Devuelve (resp, modelo_usado).

    - Si el modelo está SOBRECARGADO (503/alta demanda), espera 2 s y reintenta.
    - Si sigue caído, o el modelo no está disponible (404), prueba el modelo de
      RESPALDO (que puede tener capacidad).
    - Errores no recuperables (cuota 429, etc.) se re-lanzan tal cual (para caer
      a Claude o mostrar el mensaje adecuado)."""
    def _call(m):
        return client.models.generate_content(model=m, contents=contents, config=config), m

    try:
        return _call(model)
    except Exception as exc:
        # 1) Sobrecarga temporal → una espera corta y reintento del mismo modelo.
        if _es_error_transitorio(exc):
            logger.warning("Gemini '%s' sobrecargado (%s); reintento en 2 s…", model, exc)
            time.sleep(2)
            try:
                return _call(model)
            except Exception as exc2:
                exc = exc2
        # 2) Aún caído o modelo no disponible → probar el respaldo (otro modelo).
        if model != _MODELO_GEMINI_RESPALDO and (
            _es_error_transitorio(exc) or _es_error_modelo_no_disponible(exc)
        ):
            logger.warning("Gemini '%s' no responde (%s); pruebo respaldo '%s'.",
                           model, exc, _MODELO_GEMINI_RESPALDO)
            return _call(_MODELO_GEMINI_RESPALDO)
        raise


def _norm_modelo(model):
    """Devuelve el modelo vigente: si llega uno descontinuado, lo remapea."""
    if not model:
        return _MODELO_GEMINI
    return _MODELOS_GEMINI_REEMPLAZADOS.get(model, model)


# Precio aproximado por 1M de tokens (USD). Ajustable si cambian las tarifas.
_PRECIOS_USD = {
    'gemini-3.5-flash': (0.30, 2.50),      # modelo por defecto (entrada, salida) — aprox.
    'gemini-2.0-flash': (0.10, 0.40),      # respaldo
    'gemini-2.5-flash': (0.30, 2.50),
    'gemini-2.5-pro': (1.25, 10.00),
    _MODELO_CLAUDE: (1.00, 5.00),          # claude haiku 4.5
}
_TRM_COP = Decimal('4000')  # TRM aproximada USD→COP (ajustable).


# Códigos del catálogo `PuntoConsumoIA` (finanzas/models.py). Un identificador
# por cada punto del código que consume IA, para que cada institución elija
# dónde puede usarse su API key desde el checklist de Configuración.
PUNTO_HALU_SENTINEL_CONVIVENCIA = 'halu_sentinel_convivencia'
PUNTO_REFUERZO_NOTAS_BAJAS = 'refuerzo_notas_bajas'
PUNTO_ASISTENTE_HALU_CHAT = 'asistente_halu_chat'
PUNTO_PLANIFICADOR_CLASES_DOCENTE = 'planificador_clases_docente'
PUNTO_RESUMEN_BOLETIN_ESTUDIANTE = 'resumen_boletin_estudiante'
PUNTO_TRADUCCION_NOMBRES_MATERIA = 'traduccion_nombres_materia'
PUNTO_OPTIMIZADOR_HORARIOS = 'optimizador_horarios'
PUNTO_ANALISIS_BIENESTAR_COMPORTAMIENTO = 'analisis_bienestar_comportamiento'
PUNTO_DETECCION_PLAGIO_ENTREGAS = 'deteccion_plagio_entregas'
PUNTO_ANALISIS_CANDIDATOS_ELECTORALES = 'analisis_candidatos_electorales'
PUNTO_PIAR_ALERTAS_TEMPRANAS = 'piar_alertas_tempranas'
PUNTO_DEBERES_TRANSCRIPCION_AUDIO = 'deberes_transcripcion_audio'
PUNTO_DEBERES_LECTURA_FACIL = 'deberes_lectura_facil'
PUNTO_BOLETIN_LECTURA_FACIL = 'boletin_lectura_facil'
PUNTO_HALU_STEAM_GENERAR_PROYECTO = 'halu_steam_generar_proyecto'
PUNTO_MALLA_INDICADORES_IA = 'malla_indicadores_ia'
PUNTO_MALLA_SUGERIR_EVIDENCIAS = 'malla_sugerir_evidencias'
PUNTO_HALU_MATH_GENERAR_EJERCICIOS = 'halu_math_generar_ejercicios'
PUNTO_CUESTIONARIOS_GENERAR_PREGUNTAS = 'cuestionarios_generar_preguntas'
PUNTO_CUESTIONARIOS_SUGERIR_CALIFICACION = 'cuestionarios_sugerir_calificacion'
PUNTO_CUESTIONARIOS_LECTURA_FACIL = 'cuestionarios_lectura_facil'
PUNTO_CUESTIONARIOS_ALT_IMAGEN = 'cuestionarios_alt_imagen'
PUNTO_CUESTIONARIOS_AUDIODESCRIPCION = 'cuestionarios_audiodescripcion'
PUNTO_CUESTIONARIOS_TRANSCRIPCION_AUDIO = 'cuestionarios_transcripcion_audio'
PUNTO_SIMULACROS_GENERAR_PREGUNTAS = 'simulacros_generar_preguntas'


def puede_consumir_en(institucion, punto):
    """(bool, mensaje). ¿Esta institución tiene habilitado el consumo de IA en
    este `punto` del catálogo `PuntoConsumoIA`? Si la institución nunca marcó
    ningún punto (checklist vacío), se asume habilitada en todos — así no se
    rompe para las instituciones que ya usaban la IA antes de este control."""
    if institucion is None:
        return False, "No hay institución asociada."
    if not punto:
        return True, ''
    habilitados = institucion.puntos_ia_habilitados
    if not habilitados.exists():
        return True, ''
    if not habilitados.filter(codigo=punto).exists():
        return False, "Esta institución no tiene habilitado el uso de IA para esta función."
    return True, ''


class IATopeSuperado(Exception):
    """Se lanza cuando la institución alcanzó su tope de IA del mes (bloqueo suave)."""


class IANoHabilitadaEnPunto(IATopeSuperado):
    """Se lanza cuando la institución no habilitó el consumo de IA en este punto
    específico del checklist. Hereda de `IATopeSuperado` para que el código que
    ya atrapa esa excepción (y muestra `str(exc)` al usuario) siga funcionando
    sin cambios."""


def _mes_actual():
    now = timezone.now()
    return now.year, now.month


def _costo_cop(modelo, tin, tout):
    pin, pout = _PRECIOS_USD.get(modelo, (0.30, 2.50))
    usd = Decimal(str(tin or 0)) / Decimal('1000000') * Decimal(str(pin)) \
        + Decimal(str(tout or 0)) / Decimal('1000000') * Decimal(str(pout))
    return (usd * _TRM_COP).quantize(Decimal('0.01'))


def _tokens_gemini(resp):
    um = getattr(resp, 'usage_metadata', None)
    tin = getattr(um, 'prompt_token_count', 0) or 0
    tout = getattr(um, 'candidates_token_count', 0) or 0
    return tin, tout


def puede_usar_ia(institucion):
    """(bool, mensaje). False solo si hay tope activo, con bloqueo, y ya se superó."""
    if institucion is None:
        return True, ''
    tope = getattr(institucion, 'ia_tope_mensual_cop', 0) or 0
    if not tope or Decimal(str(tope)) <= 0:
        return True, ''
    if not getattr(institucion, 'ia_bloquear_al_superar', True):
        return True, ''  # solo mide, no bloquea
    from .models import ConsumoIA
    anio, mes = _mes_actual()
    c = ConsumoIA.objects.filter(institucion=institucion, anio=anio, mes=mes).first()
    usado = c.costo_estimado_cop if c else Decimal('0')
    if usado >= Decimal(str(tope)):
        return False, "Se alcanzó el límite de IA de este mes para la institución."
    return True, ''


def registrar_uso(institucion, modelo, tin, tout):
    """Acumula el consumo del mes (operaciones, tokens, costo) de forma atómica."""
    if institucion is None:
        return
    from .models import ConsumoIA
    anio, mes = _mes_actual()
    costo = _costo_cop(modelo, tin, tout)
    obj, _creado = ConsumoIA.objects.get_or_create(institucion=institucion, anio=anio, mes=mes)
    ConsumoIA.objects.filter(pk=obj.pk).update(
        operaciones=F('operaciones') + 1,
        tokens_in=F('tokens_in') + (tin or 0),
        tokens_out=F('tokens_out') + (tout or 0),
        costo_estimado_cop=F('costo_estimado_cop') + costo,
    )


def resumen_mes(institucion):
    """Dict con el consumo del mes en curso y el tope (para paneles)."""
    from .models import ConsumoIA
    anio, mes = _mes_actual()
    c = ConsumoIA.objects.filter(institucion=institucion, anio=anio, mes=mes).first()
    tope = Decimal(str(getattr(institucion, 'ia_tope_mensual_cop', 0) or 0))
    usado = c.costo_estimado_cop if c else Decimal('0')
    restante = (tope - usado) if tope > 0 else None
    pct = (float(usado / tope * 100) if tope > 0 else None)
    return {
        'anio': anio, 'mes': mes,
        'operaciones': c.operaciones if c else 0,
        'usado_cop': usado, 'tope_cop': tope,
        'restante_cop': restante, 'pct': pct,
    }


def gemini_generate(institucion, model, contents, config=None, punto=None):
    """Envoltura ÚNICA para llamar a Gemini con tope + medición.

    - Revisa el tope: si se superó (y está el bloqueo), lanza `IATopeSuperado`.
    - Revisa el checklist de `punto` (uno de los PUNTO_* de este módulo): si la
      institución no lo tiene habilitado, lanza `IANoHabilitadaEnPunto`.
    - Llama a `generate_content` con el modelo/config dados.
    - Registra el consumo (tokens + costo estimado).
    - Devuelve el objeto `response` (para no cambiar el código que lee `.text`).

    Úsala en TODOS los puntos que hoy hacen `genai.Client(...).models.generate_content(...)`.
    """
    ok, msg = puede_usar_ia(institucion)
    if not ok:
        raise IATopeSuperado(msg)
    ok, msg = puede_consumir_en(institucion, punto)
    if not ok:
        raise IANoHabilitadaEnPunto(msg)
    from google import genai
    model = _norm_modelo(model)  # remapea modelos descontinuados (evita 404)
    api_key = _google_api_key(institucion)
    client = genai.Client(api_key=api_key)
    resp, usado = _gemini_generate(client, model, contents, config)
    try:
        tin, tout = _tokens_gemini(resp)
        registrar_uso(institucion, usado, tin, tout)
    except Exception:
        pass
    return resp


def generar_texto(institucion, prompt, json=False, punto=None):
    """Genera texto con IA (Gemini principal, Claude Haiku respaldo). Aplica tope y
    registra consumo. Devuelve (ok, texto_o_mensaje)."""
    ok, msg = puede_usar_ia(institucion)
    if not ok:
        return False, msg
    ok, msg = puede_consumir_en(institucion, punto)
    if not ok:
        return False, msg

    gkey = _google_api_key(institucion)
    if gkey:
        try:
            from google import genai
            from google.genai import types
            client = genai.Client(api_key=gkey)
            cfg = types.GenerateContentConfig(response_mime_type="application/json") if json else None
            resp, usado = _gemini_generate(client, _MODELO_GEMINI, prompt, cfg)
            tin, tout = _tokens_gemini(resp)
            registrar_uso(institucion, usado, tin, tout)
            txt = (resp.text or '').strip()
            if txt:
                return True, txt
        except Exception as exc:
            logger.warning("IA Gemini falló: %s", exc)

    ckey = _claude_api_key(institucion)
    if ckey:
        try:
            import anthropic
            client = anthropic.Anthropic(api_key=ckey)
            m = client.messages.create(
                model=_MODELO_CLAUDE, max_tokens=2048,
                messages=[{"role": "user", "content": prompt}],
            )
            txt = "\n".join(b.text for b in m.content if getattr(b, 'type', '') == 'text').strip()
            u = getattr(m, 'usage', None)
            registrar_uso(institucion, _MODELO_CLAUDE,
                          getattr(u, 'input_tokens', 0), getattr(u, 'output_tokens', 0))
            if txt:
                return True, txt
        except Exception as exc:
            logger.warning("IA Claude falló: %s", exc)

    if not gkey and not ckey:
        return False, "La institución no tiene configurada una API de IA (Gemini o Claude)."
    return False, "La IA no está disponible en este momento (cuota/límite o error). Intenta más tarde."


_PROMPT_LECTURA_FACIL = (
    "Reescribe el siguiente texto escolar en 'lectura fácil' para una persona con "
    "dificultades de lectura o comprensión. Usa frases cortas y palabras sencillas, "
    "conserva EXACTAMENTE el significado y no agregues información nueva. Responde "
    "solo con el texto reescrito, en español.\n\nTexto:\n\"\"\"{texto}\"\"\""
)


def simplificar_texto(institucion, texto, punto=None):
    """Reescribe un texto en 'lectura fácil' con IA (apoyo a la comprensión).
    Aplica el tope de IA de la institución y registra el consumo. Devuelve
    (ok, texto_o_mensaje). Usado por cuestionarios, deberes y boletín, cada uno
    con su propio `punto` del checklist."""
    texto = (texto or '').strip()
    if not texto:
        return False, "No hay texto para simplificar."
    return generar_texto(institucion, _PROMPT_LECTURA_FACIL.format(texto=texto), punto=punto)


def generar_desde_imagen(institucion, data, mime, prompt, punto=None):
    """Describe/analiza una imagen con Gemini (visión). Aplica tope y registra
    consumo. Devuelve (ok, texto_o_mensaje)."""
    ok, msg = puede_usar_ia(institucion)
    if not ok:
        return False, msg
    ok, msg = puede_consumir_en(institucion, punto)
    if not ok:
        return False, msg
    gkey = _google_api_key(institucion)
    if not gkey:
        return False, "Para analizar imágenes se necesita la API de Google (Gemini) de la institución."
    try:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=gkey)
        resp, usado = _gemini_generate(
            client, _MODELO_GEMINI,
            [types.Part.from_bytes(data=data, mime_type=mime), prompt],
        )
        tin, tout = _tokens_gemini(resp)
        registrar_uso(institucion, usado, tin, tout)
        txt = (resp.text or '').strip()
        if txt:
            return True, txt
        return False, "La IA no devolvió una respuesta."
    except Exception as exc:
        logger.warning("IA Gemini (imagen) falló: %s", exc)
        return False, "La IA no está disponible en este momento (cuota/límite o error)."


_PROMPT_TRANSCRIBIR = (
    "Transcribe fielmente el audio a texto en español, como subtítulo para un "
    "estudiante sordo o con dificultad auditiva. Escribe solo la transcripción, "
    "sin comentarios, marcas de tiempo ni interpretación. Conserva el sentido y "
    "la puntuación natural."
)


def transcribir_audio(institucion, data, mime, prompt=None, punto=None):
    """Transcribe un audio a texto con Gemini (subtítulos/accesibilidad auditiva).
    Aplica el tope de IA y registra el consumo. Devuelve (ok, texto_o_mensaje).

    `data` son los bytes del audio; `mime` su tipo (audio/mpeg, audio/ogg, …).
    Usa exclusivamente la credencial Gemini de LA institución (regla multi-tenant).
    """
    ok, msg = puede_usar_ia(institucion)
    if not ok:
        return False, msg
    ok, msg = puede_consumir_en(institucion, punto)
    if not ok:
        return False, msg
    gkey = _google_api_key(institucion)
    if not gkey:
        return False, "Para transcribir audio se necesita la API de Google (Gemini) de la institución."
    try:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=gkey)
        resp, usado = _gemini_generate(
            client, _MODELO_GEMINI,
            [
                types.Part.from_bytes(data=data, mime_type=mime),
                prompt or _PROMPT_TRANSCRIBIR,
            ],
        )
        tin, tout = _tokens_gemini(resp)
        registrar_uso(institucion, usado, tin, tout)
        txt = (resp.text or '').strip()
        if txt:
            return True, txt
        return False, "La IA no devolvió una transcripción."
    except Exception as exc:
        logger.warning("IA Gemini (audio) falló: %s", exc)
        return False, "La IA no está disponible en este momento (cuota/límite o error)."
