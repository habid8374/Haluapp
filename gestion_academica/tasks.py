# gestion_academica/tasks.py

from celery import shared_task
from .models import PeriodoAcademico, Estudiante, Curso, Calificacion
from .utils import calcular_estado_academico_curso
from django.utils import timezone
from decimal import Decimal
import json
from .models import PlaneacionClase, DetalleClase
from google import genai
from google.genai import types
from django.db import transaction
from django.urls import reverse
from allauth.socialaccount.models import SocialToken
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from celery.exceptions import SoftTimeLimitExceeded, MaxRetriesExceededError
from django.contrib.auth import get_user_model
from datetime import time, timedelta, date
import traceback
import re
import docx
import PyPDF2
import io

import logging

from .models import ( 
    Usuario, BloqueHorario, 
    PeriodoAcademico, Candidato, 
    AnotacionObservador, 
    AnalisisComportamientoIA, 
    Notificacion, PeriodoAcademico, 
    Docente, Curso, Aula, Grado, EntregaDeber
)

from finanzas.models import InstitucionEducativa
from finanzas.institucion_credentials import google_api_key as get_inst_google_api_key
from finanzas import ia as _ia_gate

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────────────
#  TAREA CELERY: Enviar credenciales a docentes nuevos
# ──────────────────────────────────────────────────────────────────────────────

@shared_task(name="gestion_academica.enviar_credenciales_docentes")
def enviar_credenciales_docentes(docentes_data: list, institucion_id: int):
    """Envía correo de bienvenida con usuario y contraseña a cada docente nuevo.

    ``docentes_data``: lista de dicts con keys: nombre, username, email, password.
    """
    from finanzas.models import InstitucionEducativa
    from admisiones.utils import enviar_correo_dinamico

    try:
        institucion = InstitucionEducativa.objects.get(pk=institucion_id)
    except InstitucionEducativa.DoesNotExist:
        logger.error("enviar_credenciales_docentes: institución %s no existe", institucion_id)
        return

    enviados = 0
    for d in docentes_data:
        email = d.get("email")
        if not email:
            continue
        nombre = d.get("nombre") or d.get("username")
        username = d.get("username")
        password = d.get("password")
        html = f"""
        <div style="font-family:Arial,sans-serif;max-width:520px;margin:auto;border:1px solid #e5e7eb;border-radius:10px;overflow:hidden;">
          <div style="background:linear-gradient(135deg,#4f46e5,#7c3aed);padding:28px 32px;text-align:center;">
            <h2 style="color:#fff;margin:0;font-size:22px;">Bienvenido/a a {institucion.nombre}</h2>
            <p style="color:#c7d2fe;margin:6px 0 0;">Tu cuenta docente ha sido creada</p>
          </div>
          <div style="padding:28px 32px;background:#fff;">
            <p style="color:#374151;">Hola <strong>{nombre}</strong>,</p>
            <p style="color:#374151;">Tu cuenta en <strong>Halu Plataforma Escolar</strong> está lista. Estas son tus credenciales de acceso:</p>
            <div style="background:#f3f4f6;border-radius:8px;padding:16px 20px;margin:20px 0;">
              <p style="margin:0 0 8px;color:#6b7280;font-size:13px;">USUARIO</p>
              <p style="margin:0 0 16px;font-size:18px;font-weight:700;color:#1f2937;letter-spacing:1px;">{username}</p>
              <p style="margin:0 0 8px;color:#6b7280;font-size:13px;">CONTRASEÑA TEMPORAL</p>
              <p style="margin:0;font-size:18px;font-weight:700;color:#4f46e5;letter-spacing:2px;">{password}</p>
            </div>
            <p style="color:#ef4444;font-size:13px;">⚠️ Por seguridad, cambia tu contraseña la primera vez que inicies sesión.</p>
            <p style="color:#6b7280;font-size:12px;margin-top:24px;">Si tienes preguntas, contacta al administrador de tu institución.</p>
          </div>
        </div>
        """
        try:
            enviar_correo_dinamico(
                institucion=institucion,
                asunto=f"Bienvenido/a a {institucion.nombre} — Tus credenciales de acceso",
                destinatarios=[email],
                html_content=html,
            )
            enviados += 1
        except Exception as exc:
            logger.warning("enviar_credenciales_docentes: fallo para %s: %s", email, exc)

    logger.info("enviar_credenciales_docentes: %d/%d correos enviados (inst=%s)", enviados, len(docentes_data), institucion_id)


# ──────────────────────────────────────────────────────────────────────────────
#  TAREA CELERY: Calcular Corte Preventivo
# ──────────────────────────────────────────────────────────────────────────────

@shared_task(bind=True, max_retries=2)
def calcular_corte_preventivo_task(self, corte_id, user_id=None):
    """
    Calcula todos los ResultadoCorteEstudiante y DetalleMateriaCortePrev
    para un CortePreventivo dado. Ejecuta en background (Celery).
    Notifica al coordinador vía WebSocket al terminar.
    """
    from decimal import Decimal, InvalidOperation
    from django.db.models import Avg, Q
    from channels.layers import get_channel_layer
    from asgiref.sync import async_to_sync
    from .models import (
        CortePreventivo, ResultadoCorteEstudiante, DetalleMateriaCortePrev,
        ConfiguracionCortePreventivo, Estudiante, Curso, ActividadCalificable,
        Calificacion, RegistroAsistencia, Notificacion,
    )

    channel_layer = get_channel_layer()

    def _notify(uid, tipo, titulo, mensaje, extra=None):
        if not uid:
            return
        extra = extra or {}
        try:
            Notificacion.objects.create(
                destinatario_id=uid, institucion=inst,
                mensaje=mensaje, enlace=extra.get('url', ''),
            )
        except Exception:
            logger.exception("No se pudo guardar la Notificacion de corte preventivo para uid=%s", uid)
        if not channel_layer:
            return
        try:
            payload = {
                'type': 'send_notification', 'kind': 'corte_preventivo',
                'title': titulo, 'message': mensaje, 'severity': tipo,
            }
            payload.update(extra)
            async_to_sync(channel_layer.group_send)(
                f'user_{uid}', payload
            )
        except Exception:
            pass

    try:
        corte = CortePreventivo.objects.select_related(
            'grado', 'periodo_academico', 'institucion'
        ).get(pk=corte_id)
    except CortePreventivo.DoesNotExist:
        return

    corte.estado = 'CALCULANDO'
    corte.save(update_fields=['estado'])

    inst = corte.institucion
    try:
        cfg = ConfiguracionCortePreventivo.objects.get(institucion=inst)
        umbral_alto  = cfg.umbral_riesgo_bajo
        umbral_medio = cfg.umbral_riesgo_medio
        pct_inasist  = cfg.porcentaje_inasistencia_alerta
    except ConfiguracionCortePreventivo.DoesNotExist:
        umbral_alto  = Decimal('2.9')
        umbral_medio = Decimal('3.4')
        pct_inasist  = 20

    def _nivel_desempeno(nota):
        if nota is None:
            return 'SIN_DATOS'
        if nota >= Decimal('4.6'):
            return 'SUPERIOR'
        if nota >= Decimal('4.0'):
            return 'ALTO'
        if nota >= Decimal('3.0'):
            return 'BASICO'
        return 'BAJO'

    fecha_corte = corte.fecha_corte
    grado       = corte.grado
    periodo     = corte.periodo_academico

    # Cursos del grado en el período
    cursos = list(
        Curso.objects.filter(
            grado=grado, periodo_academico=periodo, institucion=inst
        ).select_related('materia')
    )

    # Estudiantes activos del grado
    estudiantes = list(
        Estudiante.objects.filter(
            grado_actual=grado, institucion=inst, activo=True
        ).select_related('usuario')
    )

    total_en_riesgo = 0

    for estudiante in estudiantes:
        promedios_materias = []
        total_actvs_registradas = 0
        total_actvs_calificadas = 0
        materias_en_riesgo = 0

        detalles_a_crear = []

        for curso in cursos:
            # Actividades hasta la fecha de corte
            actividades = ActividadCalificable.objects.filter(
                curso=curso, institucion=inst,
                fecha_publicacion__lte=fecha_corte
            )
            cant_actividades = actividades.count()
            total_actvs_registradas += cant_actividades

            # Calificaciones del estudiante en esas actividades
            cals = Calificacion.objects.filter(
                estudiante=estudiante,
                actividad_calificable__in=actividades,
                actividad_calificable__institucion=inst,
                valor_numerico__isnull=False,
            ).select_related('actividad_calificable__tipo_actividad')

            cant_calificadas = cals.count()
            total_actvs_calificadas += cant_calificadas
            pendientes = cant_actividades - cant_calificadas

            # Calcular promedio ponderado si hay porcentajes, sino promedio simple
            promedio_materia = None
            if cant_calificadas > 0:
                # Verificar si hay porcentajes en tipos de actividad
                tiene_porcentajes = cals.filter(
                    actividad_calificable__tipo_actividad__porcentaje__isnull=False
                ).exists()

                if tiene_porcentajes:
                    suma_ponderada = Decimal('0')
                    suma_pesos     = Decimal('0')
                    for cal in cals:
                        peso = cal.actividad_calificable.tipo_actividad.porcentaje or Decimal('0')
                        suma_ponderada += (cal.valor_numerico or Decimal('0')) * peso
                        suma_pesos += peso
                    if suma_pesos > 0:
                        promedio_materia = (suma_ponderada / suma_pesos).quantize(Decimal('0.01'))
                else:
                    suma = sum(c.valor_numerico for c in cals if c.valor_numerico)
                    promedio_materia = (suma / cant_calificadas).quantize(Decimal('0.01'))

            en_riesgo_materia = (
                promedio_materia is not None and promedio_materia < umbral_alto
            )
            if en_riesgo_materia:
                materias_en_riesgo += 1
            if promedio_materia is not None:
                promedios_materias.append(promedio_materia)

            # Buscar o crear el resultado existente para idempotencia
            try:
                detalle_obj = DetalleMateriaCortePrev.objects.get(
                    resultado_estudiante__corte=corte,
                    resultado_estudiante__estudiante=estudiante,
                    curso=curso,
                    institucion=inst,
                )
                detalle_obj.promedio_materia        = promedio_materia
                detalle_obj.nivel_desempeno         = _nivel_desempeno(promedio_materia)
                detalle_obj.en_riesgo               = en_riesgo_materia
                detalle_obj.actividades_registradas = cant_actividades
                detalle_obj.actividades_calificadas = cant_calificadas
                detalle_obj.actividades_pendientes  = pendientes
                detalle_obj.save()
            except DetalleMateriaCortePrev.DoesNotExist:
                detalles_a_crear.append({
                    'curso': curso,
                    'promedio_materia': promedio_materia,
                    'nivel_desempeno': _nivel_desempeno(promedio_materia),
                    'en_riesgo': en_riesgo_materia,
                    'actividades_registradas': cant_actividades,
                    'actividades_calificadas': cant_calificadas,
                    'actividades_pendientes': pendientes,
                })

        # Calcular promedio general
        promedio_general = None
        if promedios_materias:
            promedio_general = (sum(promedios_materias) / len(promedios_materias)).quantize(Decimal('0.01'))

        # Asistencia
        registros_asist = RegistroAsistencia.objects.filter(
            estudiante=estudiante, institucion=inst,
            fecha_solo__lte=fecha_corte,
            curso__in=cursos,
        )
        total_registros = registros_asist.count()
        presentes = registros_asist.filter(estado__in=['PRESENTE', 'TARDANZA']).count()
        pct_asistencia = None
        if total_registros > 0:
            pct_asistencia = Decimal(str(round(presentes / total_registros * 100, 1)))
        pct_inasistencia_real = Decimal('100') - (pct_asistencia or Decimal('100'))

        # Nivel de riesgo
        if promedio_general is not None and promedio_general < umbral_alto:
            nivel_riesgo = 'ALTO'
        elif pct_inasistencia_real >= Decimal(str(pct_inasist)):
            nivel_riesgo = 'ALTO'
        elif promedio_general is not None and promedio_general < umbral_medio:
            nivel_riesgo = 'MEDIO'
        elif materias_en_riesgo >= 2:
            nivel_riesgo = 'MEDIO'
        elif materias_en_riesgo == 1:
            nivel_riesgo = 'BAJO'
        else:
            nivel_riesgo = 'SIN_RIESGO'

        if nivel_riesgo in ('ALTO', 'MEDIO'):
            total_en_riesgo += 1

        # Crear o actualizar ResultadoCorteEstudiante
        resultado, _ = ResultadoCorteEstudiante.objects.update_or_create(
            corte=corte, estudiante=estudiante, institucion=inst,
            defaults={
                'promedio_general':              promedio_general,
                'nivel_desempeno_general':       _nivel_desempeno(promedio_general),
                'nivel_riesgo':                  nivel_riesgo,
                'porcentaje_asistencia':         pct_asistencia,
                'total_actividades_registradas': total_actvs_registradas,
                'total_actividades_calificadas': total_actvs_calificadas,
                'materias_en_riesgo_count':      materias_en_riesgo,
            }
        )

        # Crear los detalles pendientes
        for d in detalles_a_crear:
            DetalleMateriaCortePrev.objects.get_or_create(
                resultado_estudiante=resultado,
                curso=d['curso'],
                institucion=inst,
                defaults={
                    'promedio_materia':       d['promedio_materia'],
                    'nivel_desempeno':        d['nivel_desempeno'],
                    'en_riesgo':              d['en_riesgo'],
                    'actividades_registradas': d['actividades_registradas'],
                    'actividades_calificadas': d['actividades_calificadas'],
                    'actividades_pendientes':  d['actividades_pendientes'],
                }
            )

    # Actualizar totales del corte
    corte.total_estudiantes_evaluados = len(estudiantes)
    corte.total_en_riesgo = total_en_riesgo
    corte.estado = 'BORRADOR'
    corte.save(update_fields=['total_estudiantes_evaluados', 'total_en_riesgo', 'estado'])

    # Notificar al coordinador vía WebSocket
    uid = user_id or (corte.generado_por_id)
    _notify(
        uid, 'success',
        '✅ Corte Preventivo Calculado',
        f'"{corte.nombre_corte}" — {len(estudiantes)} estudiantes evaluados, '
        f'{total_en_riesgo} en riesgo. Ya puedes revisar y publicar.',
        {'url': f'/academico/cortes-preventivos/{corte.pk}/'}
    )
    return {'corte_id': corte_id, 'estudiantes': len(estudiantes), 'en_riesgo': total_en_riesgo}

@shared_task
def generar_ranking_institucional_task(periodo_id):
    """
    Tarea de Celery que calcula el ranking general de la institución
    y devuelve los resultados en formato JSON.
    """
    periodo = PeriodoAcademico.objects.get(pk=periodo_id)
    institucion = periodo.institucion
    estudiantes = Estudiante.objects.filter(
        institucion=institucion, activo=True, grado_actual__tipo_evaluacion='CUANTITATIVO'
    )

    ranking_data = []
    for estudiante in estudiantes:
        # (Aquí va la misma lógica de cálculo de promedio que ya conoces)
        cursos = Curso.objects.filter(grado=estudiante.grado_actual, periodo_academico=periodo)
        total_puntos = Decimal('0.0')
        total_ihs = 0
        for curso in cursos:
            estado = calcular_estado_academico_curso(curso, estudiante)
            nota = estado.get('nota_final_ponderada')
            if nota is not None and curso.materia.intensidad_horaria_semanal > 0:
                total_puntos += nota * curso.materia.intensidad_horaria_semanal
                total_ihs += curso.materia.intensidad_horaria_semanal
        promedio = total_puntos / total_ihs if total_ihs > 0 else None
        if promedio is not None:
            ranking_data.append({
                'nombre_estudiante': estudiante.usuario.get_full_name(),
                'nombre_grado': estudiante.grado_actual.nombre,
                'promedio': float(promedio)
            })
            
    # Ordenamos los resultados
    reporte_final = sorted(ranking_data, key=lambda x: x['promedio'], reverse=True)
    
    # Devolvemos el resultado como un JSON
    return json.dumps(reporte_final)

def _primera_ocurrencia_dia(fecha_inicio_periodo, dia_semana):
    """
    Devuelve la primera fecha real del día de la semana indicado que cae
    dentro del período académico.

    BloqueHorario.dia_semana y date.weekday() usan el mismo convenio:
    0=Lunes, 1=Martes, ..., 6=Domingo.

    Ejemplo: período inicia el lunes 06/01, bloque es miércoles (2)
             → devuelve 08/01 (no 06/01).
    """
    dias_adelante = (dia_semana - fecha_inicio_periodo.weekday()) % 7
    return fecha_inicio_periodo + timedelta(days=dias_adelante)


@shared_task(bind=True, max_retries=3, default_retry_delay=180)
def sincronizar_horario_google_calendar_task(self, user_id):
    """
    Sincroniza el horario de clases de un usuario (estudiante o docente)
    con su Google Calendar principal.

    Correcciones incluidas:
    - Cada evento recurrente arranca en la primera ocurrencia real de su
      día de la semana dentro del período (antes usaba siempre fecha_inicio).
    - Se renueva el access token OAuth si ha expirado antes de llamar la API.
    """
    from google.auth.transport.requests import Request as GoogleRequest

    try:
        user = Usuario.objects.get(pk=user_id)
        if not user.google_calendar_id:
            logger.warning(f"Usuario {user_id} sin google_calendar_id. Abortando.")
            return "Usuario sin calendario configurado."

        social_token = SocialToken.objects.get(account__user=user, account__provider='google')

        credentials = Credentials(
            token=social_token.token,
            refresh_token=social_token.token_secret,
            token_uri='https://oauth2.googleapis.com/token',
            client_id=social_token.app.client_id,
            client_secret=social_token.app.secret,
        )

        # Renovar token expirado antes de llamar a la API
        if credentials.expired and credentials.refresh_token:
            credentials.refresh(GoogleRequest())
            social_token.token = credentials.token
            social_token.save(update_fields=['token'])
            logger.info(f"Token OAuth renovado para usuario {user_id}.")

        service = build('calendar', 'v3', credentials=credentials)

        periodo_activo = PeriodoAcademico.objects.filter(
            institucion=user.institucion_asociada, activo=True
        ).first()
        if not periodo_activo:
            logger.error(f"Sin período activo para usuario {user_id}.")
            return "Sin periodo activo."

        bloques_horario = BloqueHorario.objects.none()
        if hasattr(user, 'estudiante'):
            bloques_horario = BloqueHorario.objects.filter(
                curso__grado=user.estudiante.grado_actual,
                curso__periodo_academico=periodo_activo,
            )
        elif hasattr(user, 'docente'):
            bloques_horario = BloqueHorario.objects.filter(
                curso__docentes_asignados=user.docente,
                curso__periodo_academico=periodo_activo,
            )

        dias_rrule = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU']

        for bloque in bloques_horario:
            if bloque.google_event_id:
                continue  # Ya sincronizado (actualización pendiente en Fase 3)

            # Primera ocurrencia REAL del día del bloque dentro del período
            fecha_inicio_evento = _primera_ocurrencia_dia(
                periodo_activo.fecha_inicio, bloque.dia_semana
            )
            if fecha_inicio_evento > periodo_activo.fecha_fin:
                logger.warning(
                    f"Bloque {bloque.pk} ({dias_rrule[bloque.dia_semana]}) sin "
                    f"ocurrencias en el período. Se omite."
                )
                continue

            docentes = ', '.join(
                d.usuario.get_full_name()
                for d in bloque.curso.docentes_asignados.all()
            )
            evento = {
                'summary': f"{bloque.curso.materia.nombre_materia} - {bloque.curso.grado.nombre}",
                'location': bloque.aula.nombre if bloque.aula else '',
                'description': f"Clase impartida por: {docentes}",
                'start': {
                    'dateTime': (
                        f"{fecha_inicio_evento.strftime('%Y-%m-%d')}"
                        f"T{bloque.hora_inicio.strftime('%H:%M:%S')}"
                    ),
                    'timeZone': 'America/Bogota',
                },
                'end': {
                    'dateTime': (
                        f"{fecha_inicio_evento.strftime('%Y-%m-%d')}"
                        f"T{bloque.hora_fin.strftime('%H:%M:%S')}"
                    ),
                    'timeZone': 'America/Bogota',
                },
                'recurrence': [
                    f"RRULE:FREQ=WEEKLY;BYDAY={dias_rrule[bloque.dia_semana]};"
                    f"UNTIL={periodo_activo.fecha_fin.strftime('%Y%m%dT235959Z')}"
                ],
            }

            created_event = service.events().insert(
                calendarId=user.google_calendar_id, body=evento
            ).execute()

            bloque.google_event_id = created_event.get('id')
            bloque.save(update_fields=['google_event_id'])
            logger.info(f"Evento '{evento['summary']}' creado para usuario {user_id}.")

        return f"Sincronización completada para usuario {user_id}."

    except Exception as e:
        logger.error(f"Error sincronización calendario usuario {user_id}: {e}", exc_info=True)
        raise self.retry(exc=e)   
    

@shared_task(bind=True, max_retries=3, default_retry_delay=180, soft_time_limit=150, time_limit=180)
def generar_contenido_planeacion_task(self, planeacion_id):
    """
    Tarea de Celery que genera el contenido de una planeación.
    VERSIÓN FINAL: Basada en tu código, con manejo de errores de JSON mejorado.
    """
    planeacion = None
    raw_text = "" # Inicializamos la variable para que esté disponible en el bloque except
    try:
        planeacion = PlaneacionClase.objects.get(pk=planeacion_id)

        

        api_key = get_inst_google_api_key(planeacion.curso.institucion)
        if not api_key:
            raise Exception("La institución no tiene configurada google_api_key (Gemini).")

        client = genai.Client(api_key=api_key)

        prompt = f"""
        Actúa como un experto pedagogo. Crea una planeación de clases detallada basada en la siguiente información.
        La respuesta debe ser únicamente un objeto JSON válido, sin markdown.

        Información base:
        - Título de la Unidad: "{planeacion.titulo}"
        - Curso: "{planeacion.curso.materia.nombre_materia}" para "{planeacion.curso.grado.nombre}"
        - Metodología: "{planeacion.get_metodologia_display()}"
        - Duración: {planeacion.duracion_clases} clase(s)

        Estructura JSON requerida:
        {{
          "objetivos_aprendizaje": "Un párrafo con los objetivos de la unidad.",
          "recursos_necesarios": "Una lista de recursos necesarios.",
          "criterios_evaluacion": "Un párrafo con los criterios de evaluación.",
          "clases": [
            {{
              "numero_clase": 1,
              "tema_clase": "Título específico para esta clase.",
              "actividades_inicio": "Actividades para empezar la clase.",
              "actividades_desarrollo": "Actividades principales de la clase.",
              "actividades_cierre": "Actividades para concluir la clase."
            }}
          ]
        }}

        Asegúrate de que la lista "clases" contenga exactamente {planeacion.duracion_clases} objetos.
        """

        response = _ia_gate.gemini_generate(
            planeacion.curso.institucion, 'gemini-2.0-flash', prompt,
            punto=_ia_gate.PUNTO_PLANIFICADOR_CLASES_DOCENTE,
        )

        # Tu lógica de limpieza es excelente, la mantenemos
        raw_text = response.text.strip() if hasattr(response, "text") and response.text else ""

        if not raw_text:
            feedback = getattr(response, 'prompt_feedback', 'Sin contenido ni feedback. Posiblemente se superó la cuota de la API.')
            raise ValueError(f"La IA no generó contenido. Feedback: {feedback}")

        if raw_text.startswith("```json"):
            raw_text = raw_text.removeprefix("```json").strip()
        if raw_text.endswith("```"):
            raw_text = raw_text.removesuffix("```").strip()

        ai_data = json.loads(raw_text)

        with transaction.atomic():
            planeacion.objetivos_aprendizaje = ai_data.get('objetivos_aprendizaje')
            planeacion.recursos_necesarios = ai_data.get('recursos_necesarios')
            planeacion.criterios_evaluacion = ai_data.get('criterios_evaluacion')
            planeacion.estado_generacion = PlaneacionClase.EstadoGeneracion.COMPLETADO
            planeacion.save(update_fields=[
                'objetivos_aprendizaje',
                'recursos_necesarios',
                'criterios_evaluacion',
                'estado_generacion'
            ])

            planeacion.detalles_clase.all().delete()
            for detalle in ai_data.get('clases', []):
                DetalleClase.objects.create(
                    planeacion=planeacion,
                    numero_clase=detalle.get('numero_clase'),
                    tema_clase=detalle.get('tema_clase'),
                    actividades_inicio=detalle.get('actividades_inicio'),
                    actividades_desarrollo=detalle.get('actividades_desarrollo'),
                    actividades_cierre=detalle.get('actividades_cierre')
                )

        logger.info(f"Contenido de la planeación {planeacion.id} generado exitosamente.")
        return "Generación exitosa."

    # --- INICIO DE LA CORRECCIÓN CLAVE ---
    except json.JSONDecodeError as e:
        error_message = f"La IA devolvió un formato inválido. Error: {e}. Respuesta recibida: {raw_text[:500]}..."
        logger.error(error_message, exc_info=True)
        if planeacion:
            planeacion.estado_generacion = PlaneacionClase.EstadoGeneracion.FALLIDO
            planeacion.error_generacion = error_message
            planeacion.save(update_fields=['estado_generacion', 'error_generacion'])
        return "Error final: Formato JSON inválido." # No reintentamos
    # --- FIN DE LA CORRECCIÓN CLAVE ---

    except Exception as e:
        logger.error(f"Error en la tarea de planeación para ID {planeacion_id}: {e}", exc_info=True)
        if planeacion:
            planeacion.estado_generacion = PlaneacionClase.EstadoGeneracion.FALLIDO
            planeacion.error_generacion = f"Error: {type(e).__name__} - {e}"
            planeacion.save(update_fields=['estado_generacion', 'error_generacion'])

        if "quota" in str(e).lower():
            return f"Error final: {e}"

        raise self.retry(exc=e)

@shared_task(bind=True, max_retries=2, default_retry_delay=60)
def analizar_propuesta_candidato_task(self, candidato_id):
    """
    Tarea de Celery que toma la propuesta de un candidato, la envía a la IA de Gemini
    para su análisis y guarda el resultado en la base de datos.
    """
    try:
        candidato = Candidato.objects.get(pk=candidato_id)
        
        api_key = get_inst_google_api_key(candidato.eleccion.institucion)
        if not api_key:
            raise Exception("La institución no tiene configurada google_api_key (Gemini).")

        _client = genai.Client(api_key=api_key)

        prompt = f"""
        Actúa como un asesor político estudiantil y analista de discursos.
        Tu tarea es analizar la siguiente propuesta de un candidato para una elección escolar.
        Sé objetivo, neutral y constructivo.

        Propuesta del candidato '{candidato.estudiante.usuario.get_full_name()}':
        ---
        {candidato.propuesta}
        ---

        Por favor, genera un análisis breve (máximo 3 párrafos) que cubra los siguientes puntos:
        1.  **Puntos Clave:** Identifica las 2 o 3 ideas más importantes de la propuesta.
        2.  **Viabilidad:** Evalúa de forma realista qué tan factibles son las propuestas en un entorno escolar.
        3.  **Impacto Potencial:** Describe el posible impacto positivo que tendrían estas propuestas en la comunidad estudiantil.

        La respuesta debe ser solo el texto del análisis, sin títulos ni formato adicional.
        """

        response = _ia_gate.gemini_generate(
            candidato.eleccion.institucion, 'gemini-2.5-pro', prompt,
            punto=_ia_gate.PUNTO_ANALISIS_CANDIDATOS_ELECTORALES,
        )

        if not response.parts:
            feedback = getattr(response, 'prompt_feedback', 'Razón desconocida.')
            raise Exception(f"La IA no generó contenido. Feedback: {feedback}")

        # Guardamos el análisis (sanitizado: defensa en profundidad frente a
        # HTML/JS que pudiera venir en la respuesta de la IA).
        candidato.analisis_ia = _sanitize_ai(response.text)
        candidato.save(update_fields=['analisis_ia'])
        
        logger.info(f"Análisis de IA generado exitosamente para el candidato ID {candidato_id}.")
        return f"Análisis completado para el candidato {candidato_id}."

    except Exception as e:
        logger.error(f"Error en la tarea de análisis de propuesta para el candidato ID {candidato_id}: {e}", exc_info=True)
        raise self.retry(exc=e)        
    

@shared_task
def analizar_comportamiento_task(user_id):
    """
    Tarea de Celery que analiza el comportamiento y notifica al usuario al finalizar.
    Versión final y robusta.
    """
    print("Iniciando tarea de análisis de comportamiento...")
    User = get_user_model()
    try:
        usuario_solicitante = User.objects.get(pk=user_id)
        institucion = usuario_solicitante.institucion_asociada
    except (User.DoesNotExist, AttributeError):
        print(f"Error: No se encontró el usuario o la institución para el user_id {user_id}")
        return "Error: Usuario no válido."

    try:
        api_key = get_inst_google_api_key(institucion)
        if not api_key:
            raise ValueError("Institución sin google_api_key (Gemini).")
        _client_comportamiento = genai.Client(api_key=api_key)
    except Exception as e:
        print(f"Error CRÍTICO al configurar la API de Google: {e}")
        # Notificamos al usuario del error de configuración
        Notificacion.objects.create(
            destinatario=usuario_solicitante,
            mensaje=f"No se pudo completar el análisis. Error de configuración de la IA: {e}",
            institucion=institucion
        )
        return f"Error de configuración de API: {e}"

    fecha_limite = timezone.now() - timedelta(days=90)
    estudiantes_activos = Estudiante.objects.filter(activo=True, institucion=institucion)
    total_analizados = 0

    for estudiante in estudiantes_activos:
        anotaciones = AnotacionObservador.objects.filter(
            estudiante=estudiante,
            fecha_hora__gte=fecha_limite
        ).order_by('fecha_hora')

        if anotaciones.count() < 3: # Solo analizar si hay suficiente historial
            continue

        historial_texto = "\n".join(
            [f"- Fecha: {a.fecha_hora.strftime('%Y-%m-%d')}, Anotación: '{a.descripcion}'" for a in anotaciones]
        )

        prompt = f"""
        Actúa como un psicólogo educativo experto llamado HALU. A continuación, te presento un historial de anotaciones del observador para el estudiante {estudiante.usuario.get_full_name()}.
        
        Historial de los últimos 90 días:
        {historial_texto}

        Por favor, analiza este historial y realiza dos tareas:
        1. Escribe un resumen conciso (máximo 100 palabras) sobre el comportamiento general, tendencias o posibles patrones de riesgo que observes. Sé objetivo y profesional.
        2. Identifica y extrae hasta 3 patrones o temas clave del historial.

        Devuelve tu análisis en un formato JSON válido con las claves "resumen_ia" y "patrones_detectados" (una lista de strings).
        """

        try:
            response = _ia_gate.gemini_generate(
                institucion, 'gemini-2.0-flash', prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json"),
                punto=_ia_gate.PUNTO_ANALISIS_BIENESTAR_COMPORTAMIENTO,
            )
            json_text = response.text.strip().replace("```json", "").replace("```", "")
            analisis_data = json.loads(json_text)

            AnalisisComportamientoIA.objects.update_or_create(
                estudiante=estudiante,
                institucion=institucion,
                defaults={
                    'resumen_ia': analisis_data.get("resumen_ia"),
                    'patrones_detectados': analisis_data.get("patrones_detectados"),
                    'fecha_analisis': timezone.now()
                }
            )
            total_analizados += 1
        except Exception as e:
            print(f"Error procesando al estudiante {estudiante.id}: {e}")

    mensaje_final = f"Análisis de comportamiento finalizado. Se procesaron los historiales de {total_analizados} estudiantes."
    print(mensaje_final)

    Notificacion.objects.create(
        destinatario=usuario_solicitante,
        mensaje=mensaje_final,
        enlace=reverse('gestion_academica:dashboard_bienestar'),
        institucion=institucion
    )

    return mensaje_final



@shared_task
def generar_propuesta_horario_task(periodo_pk, institucion_id, grado_pk): # <-- Nuevo parámetro
    """
    Genera una propuesta de horario para un GRADO específico.
    """
    try:
        # 1. Recopilamos datos, ahora filtrados por el grado
        periodo = PeriodoAcademico.objects.get(pk=periodo_pk)
        grado = Grado.objects.get(pk=grado_pk)
        
        # Filtramos los cursos por grado
        cursos = Curso.objects.filter(periodo_academico=periodo, grado_id=grado_pk)
        
        # Filtramos los docentes que enseñan en esos cursos
        docentes_ids = cursos.values_list('docentes_asignados', flat=True)
        docentes = Docente.objects.filter(pk__in=set(docentes_ids)).prefetch_related('disponibilidades', 'cursos_impartidos__materia')

        aulas = Aula.objects.filter(institucion_id=institucion_id)

        # 2. Formatear las restricciones para el prompt (ahora mucho más enfocado)
        docentes_texto = "\n".join([f"- {d.usuario.get_full_name()} (ID: {d.pk})." for d in docentes])
        cursos_texto = "\n".join([f"- Curso ID {c.pk}: '{c.materia.nombre_materia}'." for c in cursos])
        aulas_texto = "\n".join([f"- Aula ID {a.pk}: '{a.nombre}' (Cap: {a.capacidad})." for a in aulas])

        # 3. Construir el prompt, ahora específico para el grado
        prompt = f"""
        Actúa como un experto en logística educativa. Tu tarea es crear un horario escolar para el grado '{grado.nombre}'.
        
        RESTRICCIONES:
        1. DOCENTES DISPONIBLES PARA ESTE GRADO:
        {docentes_texto}

        2. CURSOS A PROGRAMAR PARA ESTE GRADO:
        {cursos_texto}

        3. AULAS DISPONIBLES:
        {aulas_texto}

         4. REGLAS:
        - Horario escolar de Lunes a Viernes.
        - Las clases pueden tener duraciones variables: 45 minutos, 60 minutos o 90 minutos.
        - Para grados de 'Preescolar', el horario es de 08:00 a 12:00.
        - Para otros grados, el horario es de 06:30 a 14:00.
        - Un docente no puede estar en dos lugares al mismo tiempo.
        - Un aula no puede ser usada por dos cursos al mismo tiempo.

        TAREA:
        Genera una propuesta de horario en formato JSON (una lista de eventos).
        Cada evento debe tener estas claves: "dia", "hora_inicio", "hora_fin", "curso_id", "docente_id", "aula_id".
        Calcula la "hora_fin" basándote en la "hora_inicio" y la duración que asignes a la clase.
        Usa el formato de fecha y hora completo ISO 8601 (ej: "2025-08-04T06:30:00").
        """

        institucion_obj = InstitucionEducativa.objects.get(pk=institucion_id)
        api_key = get_inst_google_api_key(institucion_obj)
        if not api_key:
            return {'status': 'FAILURE', 'error': 'La institución no tiene configurada google_api_key (Gemini).'}

        response = _ia_gate.gemini_generate(
            institucion_obj, 'gemini-2.0-flash', prompt,
            punto=_ia_gate.PUNTO_OPTIMIZADOR_HORARIOS,
        )

        json_text = response.text
        match = re.search(r'\[.*\]', json_text, re.DOTALL)
        if not match:
             match = re.search(r'\{.*\}', json_text, re.DOTALL)

        if not match:
            raise json.JSONDecodeError("No se encontró un bloque JSON válido en la respuesta de la IA.", json_text, 0)
        
        horario_propuesto = json.loads(match.group(0))
        
        return {'status': 'SUCCESS', 'horario': horario_propuesto}

    except Exception as e:
        traceback.print_exc()
        return {'status': 'FAILURE', 'error': str(e)}   


def extract_text_from_file(file_field):
    """
    Función auxiliar para extraer texto de archivos .docx y .pdf.
    """
    try:
        file_name = file_field.name.lower()
        if file_name.endswith('.docx'):
            document = docx.Document(file_field)
            return "\n".join([para.text for para in document.paragraphs])
        elif file_name.endswith('.pdf'):
            text = ""
            # Usamos un buffer en memoria para que PyPDF2 pueda leer el archivo de Django
            pdf_buffer = io.BytesIO(file_field.read())
            reader = PyPDF2.PdfReader(pdf_buffer)
            
            # Limitamos la lectura a las primeras 10 páginas para evitar consumo excesivo de RAM
            max_pages = min(len(reader.pages), 10)
            for i in range(max_pages):
                text += reader.pages[i].extract_text()
            return text
        elif file_name.endswith('.txt'):
            return file_field.read().decode('utf-8')
        else:
            return None # Tipo de archivo no soportado
    except Exception as e:
        print(f"Error extrayendo texto del archivo {file_field.name}: {e}")
        return None

@shared_task
def analizar_plagio_tarea_task(entrega_id):
    """
    Tarea de Celery que analiza una entrega de deber para detectar posible plagio
    comparándola con otras entregas para el mismo deber.
    """
    try:
        entrega_actual = EntregaDeber.objects.select_related('deber', 'estudiante').get(pk=entrega_id)
        texto_actual = extract_text_from_file(entrega_actual.archivo_adjunto_estudiante)

        if not texto_actual or len(texto_actual) < 100: # No analizar textos muy cortos
            return f"El texto de la entrega {entrega_id} es demasiado corto para analizar."

        # Buscamos las entregas de otros estudiantes para el mismo deber
        otras_entregas = EntregaDeber.objects.filter(
            deber=entrega_actual.deber
        ).exclude(pk=entrega_id)

        mayor_similitud = 0
        texto_mas_similar = ""

        api_key = get_inst_google_api_key(entrega_actual.deber.institucion)
        if not api_key:
            return f"No se puede analizar plagio: la institución no tiene google_api_key (Gemini)."

        _client = genai.Client(api_key=api_key)

        for otra_entrega in otras_entregas:
            texto_comparar = extract_text_from_file(otra_entrega.archivo_adjunto_estudiante)
            if not texto_comparar:
                continue

            prompt = f"""
            Actúa como un detector de plagio. Compara el "Texto del Estudiante" con el "Texto de Referencia".
            Devuelve un análisis en formato JSON con una única clave: "porcentaje_similitud" (un número entero de 0 a 100).
            No añadas explicaciones, solo el JSON.

            Texto del Estudiante:
            ---
            {texto_actual[:2000]}
            ---

            Texto de Referencia:
            ---
            {texto_comparar[:2000]}
            ---
            """
            
            response = _ia_gate.gemini_generate(
                entrega_actual.deber.institucion, 'gemini-2.0-flash', prompt,
                punto=_ia_gate.PUNTO_DETECCION_PLAGIO_ENTREGAS,
            )
            json_text = response.text.strip().replace("```json", "").replace("```", "")
            resultado = json.loads(json_text)

            similitud_actual = resultado.get('porcentaje_similitud', 0)
            if similitud_actual > mayor_similitud:
                mayor_similitud = similitud_actual

        # Si la similitud supera un umbral (ej. 70%), marcamos la entrega
        if mayor_similitud >= 70:
            entrega_actual.porcentaje_similitud = mayor_similitud
            entrega_actual.alerta_plagio = True
            entrega_actual.save()

            # Notificamos al docente
            docente_a_notificar = entrega_actual.deber.curso.docentes_asignados.first()
            if docente_a_notificar:
                Notificacion.objects.create(
                    destinatario=docente_a_notificar.usuario,
                    mensaje=f"Alerta de Plagio: La entrega de '{entrega_actual.estudiante}' para la tarea '{entrega_actual.deber.titulo}' tiene una similitud del {mayor_similitud}%.",
                    enlace=reverse('gestion_academica:calificar_entrega', kwargs={'entrega_pk': entrega_id}),
                    institucion=docente_a_notificar.institucion
                )
        
        return f"Análisis de plagio para entrega {entrega_id} completado. Similitud máxima encontrada: {mayor_similitud}%."

    except EntregaDeber.DoesNotExist:
        return f"Error: No se encontró la entrega con ID {entrega_id}."
    except Exception as e:
        traceback.print_exc()
        return f"Error inesperado en el análisis de plagio: {e}"


# ======================================================================= #
#  HALU SENTINEL — Tarea de control de plazos (Resolución 1620)            #
# ======================================================================= #

@shared_task
def marcar_casos_convivencia_vencidos():
    """
    Tarea diaria que marca como VENCIDO cualquier CasoConvivencia cuyo
    plazo legal ha expirado y aún está en estado ABIERTO o EN_SEGUIMIENTO.
    También vuelve a notificar a los coordinadores responsables.

    Programar en Celery Beat:
        'sentinel-plazos-diario': {
            'task': 'gestion_academica.tasks.marcar_casos_convivencia_vencidos',
            'schedule': crontab(hour=7, minute=0),  # cada día a las 7am
        }
    """
    from .models import CasoConvivencia, Notificacion, Usuario
    from django.urls import reverse as _reverse

    ahora = timezone.now()
    casos_vencidos = CasoConvivencia.objects.filter(
        fecha_limite__lt=ahora,
        estado__in=[CasoConvivencia.Estado.ABIERTO, CasoConvivencia.Estado.EN_SEGUIMIENTO],
    ).select_related('responsable', 'institucion')

    actualizados = 0
    for caso in casos_vencidos:
        caso.estado = CasoConvivencia.Estado.VENCIDO
        caso.save(update_fields=['estado'])

        # Notificar al responsable si lo tiene asignado
        destinatarios = []
        if caso.responsable:
            destinatarios.append(caso.responsable)

        # También notificar a coordinadores de la institución
        coordinadores = Usuario.objects.filter(
            institucion_asociada=caso.institucion,
            is_staff=True,
            rol__in=['coordinador', 'administrador'],
        )
        for coord in coordinadores:
            if coord not in destinatarios:
                destinatarios.append(coord)

        url_caso = _reverse('gestion_academica:detalle_caso_convivencia', kwargs={'pk': caso.pk})
        for dest in destinatarios:
            Notificacion.objects.create(
                destinatario=dest,
                institucion=caso.institucion,
                mensaje=(
                    f"⏰ PLAZO VENCIDO — Caso {caso.radicado} ({caso.tipo_situacion}) "
                    f"sin cerrar. Requiere atención inmediata."
                ),
                enlace=url_caso,
            )

        actualizados += 1

    return f"Sentinel: {actualizados} casos marcados como VENCIDOS."


@shared_task(name='gestion_academica.tasks.generar_alertas_eventos_task')
def generar_alertas_eventos_task():
    """
    Tarea diaria: notifica eventos institucionales próximos (según sus días
    de aviso previo) y cumpleaños de estudiantes/docentes que caen HOY —
    estos últimos calculados al vuelo, nunca guardados como evento aparte.

    Programar en Celery Beat:
        'alertas-eventos-cumpleanos-diarias': {
            'task': 'gestion_academica.tasks.generar_alertas_eventos_task',
            'schedule': crontab(hour=6, minute=0),  # cada día a las 6am
        }
    """
    from .models import Docente, Estudiante, EventoInstitucional, Notificacion, Usuario
    from .views.eventos import _proxima_ocurrencia_cumple

    hoy = timezone.localdate()
    notificados = 0

    # ── Eventos institucionales manuales ─────────────────────────────────
    eventos = EventoInstitucional.objects.filter(activo=True).select_related('institucion')
    for ev in eventos:
        prox = ev.proxima_ocurrencia(desde=hoy)
        dias_para_evento = (prox - hoy).days
        ya_avisado = ev.ultima_alerta_fecha == prox
        if ya_avisado or dias_para_evento > ev.dias_aviso_previo or dias_para_evento < 0:
            continue

        roles = []
        if ev.para_docentes:
            roles.append('docente')
        if ev.para_estudiantes:
            roles.append('estudiante')
        if ev.para_familiares:
            roles.append('familiar')
        if ev.para_coordinadores:
            roles += ['coordinador', 'administrador']
        if not roles:
            continue

        destinatarios = Usuario.objects.filter(institucion_asociada=ev.institucion, rol__in=roles, is_active=True)
        cuando = "hoy" if dias_para_evento == 0 else f"en {dias_para_evento} día(s)"
        for dest in destinatarios:
            Notificacion.objects.create(
                destinatario=dest,
                institucion=ev.institucion,
                mensaje=f"📅 {ev.titulo} — {cuando} ({prox.strftime('%d/%m')}).",
                enlace=reverse('gestion_academica:cartelera_eventos'),
            )
            notificados += 1

        ev.ultima_alerta_fecha = prox
        ev.save(update_fields=['ultima_alerta_fecha'])

    # ── Cumpleaños (estudiantes y docentes) — solo el día exacto ─────────
    estudiantes = Estudiante.objects.filter(activo=True, fecha_nacimiento__isnull=False).select_related('usuario', 'institucion', 'grado_actual')
    for est in estudiantes:
        if _proxima_ocurrencia_cumple(est.fecha_nacimiento, hoy) != hoy:
            continue
        nombre = est.usuario.get_full_name() or est.usuario.username
        destinatarios = Usuario.objects.filter(
            institucion_asociada=est.institucion, is_active=True,
            rol__in=['docente', 'coordinador', 'administrador'],
        )
        for dest in destinatarios:
            Notificacion.objects.create(
                destinatario=dest,
                institucion=est.institucion,
                mensaje=f"🎂 ¡Hoy es el cumpleaños de {nombre}!",
                enlace=reverse('gestion_academica:cartelera_eventos'),
            )
            notificados += 1

    docentes = Docente.objects.filter(fecha_nacimiento__isnull=False).select_related('usuario', 'institucion')
    for doc in docentes:
        if _proxima_ocurrencia_cumple(doc.fecha_nacimiento, hoy) != hoy:
            continue
        nombre = doc.usuario.get_full_name() or doc.usuario.username
        destinatarios = Usuario.objects.filter(
            institucion_asociada=doc.institucion, is_active=True,
            rol__in=['docente', 'coordinador', 'administrador'],
        ).exclude(pk=doc.usuario_id)
        for dest in destinatarios:
            Notificacion.objects.create(
                destinatario=dest,
                institucion=doc.institucion,
                mensaje=f"🎂 ¡Hoy es el cumpleaños de {nombre}!",
                enlace=reverse('gestion_academica:cartelera_eventos'),
            )
            notificados += 1

    return f"Alertas de eventos/cumpleaños: {notificados} notificaciones creadas."


@shared_task(name='gestion_academica.tasks.generar_alertas_piar_task')
def generar_alertas_piar_task():
    """
    Tarea diaria: notifica al equipo (docente líder + coordinadores +
    psicoorientadores) cuando un estudiante con PIAR activo tiene ajustes
    (AjustePIAR) sin alcanzar. Cada institución se resuelve por separado a
    partir del propio PIAR — nunca se cruzan destinatarios ni contexto de IA
    entre instituciones distintas (multi-tenant).

    Programar en Celery Beat:
        'alertas-tempranas-piar-diarias': {
            'task': 'gestion_academica.tasks.generar_alertas_piar_task',
            'schedule': crontab(hour=7, minute=0),  # cada día a las 7am
        }
    """
    from piar.models import PIAR, AjustePIAR
    from .models import Notificacion, Usuario

    hoy = timezone.localdate()
    notificados = 0

    ajustes = AjustePIAR.objects.filter(
        alcanzado=False, piar__estado=PIAR.Estado.ACTIVO,
    ).select_related('piar__institucion', 'piar__estudiante__usuario', 'piar__docente_lider', 'materia')

    # Agrupar por PIAR para enviar un solo aviso consolidado por estudiante/día.
    piares = {}
    for ajuste in ajustes:
        piares.setdefault(ajuste.piar_id, []).append(ajuste)

    for piar_id, ajustes_pendientes in piares.items():
        piar = ajustes_pendientes[0].piar
        if piar.ultima_alerta_enviada == hoy:
            continue

        institucion = piar.institucion  # SIEMPRE del propio PIAR — nunca una query global sin scope

        destinatarios = set(Usuario.objects.filter(
            institucion_asociada=institucion, rol__in=['coordinador', 'psicologo'], is_active=True,
        ))
        if piar.docente_lider_id and piar.docente_lider.is_active:
            destinatarios.add(piar.docente_lider)
        if not destinatarios:
            continue

        materias_txt = ", ".join(
            (a.materia.nombre_materia if a.materia else "General") for a in ajustes_pendientes
        )

        consejo_ia = ""
        try:
            api_key = get_inst_google_api_key(institucion)
            if not api_key:
                raise ValueError("Institución sin google_api_key")
            prompt = (
                f"Actúa como un asesor pedagógico llamado HALU. El estudiante {piar.estudiante} "
                f"tiene un PIAR (Plan Individual de Ajustes Razonables, Decreto 1421/2017) con "
                f"{len(ajustes_pendientes)} ajuste(s) sin alcanzar en: {materias_txt}. "
                "Redacta una nota breve en español (máximo 100 palabras) para el equipo docente "
                "sugiriendo una reunión de seguimiento interdisciplinario. Tono profesional y constructivo, "
                "nunca alarmista."
            )
            response = _ia_gate.gemini_generate(
                institucion, 'gemini-2.0-flash', prompt,
                punto=_ia_gate.PUNTO_PIAR_ALERTAS_TEMPRANAS,
            )
            consejo_ia = _sanitize_ai(response.text)
        except Exception:
            consejo_ia = ""  # sin clave configurada o error de IA: se omite, no se rompe el flujo

        enlace = reverse('piar:detalle_piar', kwargs={'pk': piar.pk})
        mensaje = (
            f"PIAR de {piar.estudiante}: {len(ajustes_pendientes)} ajuste(s) sin alcanzar "
            f"({materias_txt}). Se sugiere reunión de equipo de apoyo."
        )

        for dest in destinatarios:
            Notificacion.objects.create(
                destinatario=dest, institucion=institucion,
                mensaje=mensaje, enlace=enlace, consejo_ia=consejo_ia,
            )
            notificados += 1

        try:
            from channels.layers import get_channel_layer
            from asgiref.sync import async_to_sync
            channel_layer = get_channel_layer()
            if channel_layer:
                for dest in destinatarios:
                    async_to_sync(channel_layer.group_send)(
                        f"user_{dest.pk}",
                        {
                            'type': 'send_notification', 'kind': 'piar',
                            'title': 'PIAR — objetivos sin alcanzar',
                            'message': mensaje, 'url': enlace, 'severity': 'warning',
                        }
                    )
        except Exception as ws_err:
            logger.warning("WS PIAR no disponible: %s", ws_err)

        piar.ultima_alerta_enviada = hoy
        piar.save(update_fields=['ultima_alerta_enviada'])

    return f"Alertas tempranas PIAR: {notificados} notificaciones creadas."


@shared_task(name='gestion_academica.tasks.ejecutar_backup_database', bind=True, max_retries=2)
def ejecutar_backup_database(self):
    """Tarea Celery que ejecuta el management command de backup diario."""
    from django.core.management import call_command
    from io import StringIO
    out = StringIO()
    try:
        call_command('backup_database', stdout=out, stderr=out)
        resultado = out.getvalue()
        logger.info("Backup automático completado: %s", resultado)
        return resultado
    except Exception as exc:
        logger.error("Error en backup automático: %s", exc, exc_info=True)
        raise self.retry(exc=exc, countdown=300)  # reintenta en 5 min

# ──────────────────────────────────────────────────────────────────────────────
#  TAREAS CELERY: análisis de IA fuera del request (evita bloquear el worker).
#  Antes estas llamadas a Gemini se hacían síncronas dentro de post_save y de la
#  vista de guardar notas; con muchos estudiantes bloqueaban la petición. Ahora
#  los signals/vistas solo encolan estas tareas con .delay().
# ──────────────────────────────────────────────────────────────────────────────

def _sanitize_ai(text):
    import bleach
    return bleach.clean(str(text or ''), tags=[], strip=True).strip()


@shared_task(soft_time_limit=150, time_limit=180)
def sugerir_material_de_refuerzo_task(calificacion_id):
    """Genera un consejo de refuerzo con IA para una nota baja y notifica al
    estudiante. Reconstruye la calificación por id; si la nota no está por
    debajo del mínimo de aprobación, no hace nada."""
    from .models import Calificacion, ArchivoPlanAcademico, Notificacion
    try:
        calificacion = Calificacion.objects.select_related(
            'estudiante__usuario', 'estudiante__institucion',
            'estudiante__grado_actual', 'actividad_calificable__curso__materia',
        ).get(pk=calificacion_id)
    except Calificacion.DoesNotExist:
        return

    estudiante = calificacion.estudiante
    institucion = estudiante.institucion
    nota_minima = getattr(institucion, 'nota_minima_aprobacion', Decimal('3.0'))
    if calificacion.valor_numerico is None or calificacion.valor_numerico >= nota_minima:
        return

    actividad = calificacion.actividad_calificable

    consejo_ia = ""
    try:
        api_key = get_inst_google_api_key(institucion)
        if not api_key:
            raise ValueError("Institución sin google_api_key")
        client = genai.Client(api_key=api_key)
        prompt = (
            f"Actúa como un tutor amigable y positivo llamado HALU. Un estudiante de '{estudiante.grado_actual}' "
            f"obtuvo una calificación baja de '{calificacion.valor_numerico}' en la materia de '{actividad.curso.materia.nombre_materia}' "
            f"sobre el tema '{actividad.titulo}'. "
            "Genera un consejo corto en español (máximo 150 palabras) con 2 o 3 pasos de estudio concretos y accionables. "
            "El tono debe ser alentador, nunca regañes."
        )
        response = _ia_gate.gemini_generate(
            institucion, 'gemini-2.0-flash', prompt,
            punto=_ia_gate.PUNTO_REFUERZO_NOTAS_BAJAS,
        )
        consejo_ia = _sanitize_ai(response.text)
    except Exception as e:
        logger.error("Error al generar consejo de IA (task) para calificación %s: %s", calificacion_id, e)
        consejo_ia = "Te recomendamos fuertemente repasar los temas de la actividad y consultar con tu docente. ¡Tú puedes mejorar!"

    recursos_sugeridos = ArchivoPlanAcademico.objects.filter(
        institucion=institucion, temas_relacionados__icontains=actividad.titulo
    ).distinct()
    if recursos_sugeridos.exists():
        enlace = reverse('gestion_academica:ver_material_refuerzo', kwargs={'actividad_pk': actividad.pk})
        mensaje = f"HALU tiene un plan de estudio para ti sobre '{actividad.titulo}'."
    else:
        enlace = reverse('gestion_academica:dashboard_estudiante')
        mensaje = f"HALU tiene un consejo para ayudarte a mejorar en '{actividad.titulo}'."

    Notificacion.objects.create(
        destinatario=estudiante.usuario, mensaje=mensaje, enlace=enlace,
        consejo_ia=consejo_ia, institucion=institucion,
    )


def _crear_caso_convivencia(anotacion, tipo_situacion, ai_data):
    """Crea el CasoConvivencia y notifica a coordinadores (Notificacion + WebSocket)."""
    from .models import CasoConvivencia, InvolucradoCaso, Usuario, Notificacion
    from django.utils import timezone as _tz
    try:
        if tipo_situacion == 'TIPO III':
            fecha_limite = _tz.now() + timedelta(hours=2)
        else:
            fecha_limite = _tz.now() + timedelta(days=7)

        caso = CasoConvivencia.objects.create(
            institucion=anotacion.institucion,
            tipo_situacion=tipo_situacion,
            anotacion_origen=anotacion,
            descripcion_detalle=anotacion.descripcion,
            protocolo_ia=ai_data.get('protocolo_sugerido', ''),
            fecha_limite=fecha_limite,
            es_ciberacoso=bool(ai_data.get('es_ciberacoso', False)),
        )
        InvolucradoCaso.objects.create(
            caso=caso, estudiante=anotacion.estudiante,
            rol=CasoConvivencia.RolInvolucrado.VICTIMA,
        )
        coordinadores = Usuario.objects.filter(
            institucion_asociada=anotacion.institucion,
            is_staff=True, rol__in=['coordinador', 'administrador', 'rector', 'psicologo'],
        )
        urgencia = "⚠️ URGENTE — " if tipo_situacion == 'TIPO III' else ""
        url_caso = reverse('gestion_academica:detalle_caso_convivencia', kwargs={'pk': caso.pk})
        for coord in coordinadores:
            Notificacion.objects.create(
                destinatario=coord, institucion=anotacion.institucion,
                mensaje=(f"{urgencia}Nuevo caso {tipo_situacion} abierto: "
                         f"{anotacion.estudiante} — Radicado {caso.radicado}"),
                enlace=url_caso,
            )
        try:
            from channels.layers import get_channel_layer
            from asgiref.sync import async_to_sync
            channel_layer = get_channel_layer()
            if channel_layer:
                severity = 'danger' if tipo_situacion == 'TIPO III' else 'warning'
                for coord in coordinadores:
                    async_to_sync(channel_layer.group_send)(
                        f"user_{coord.pk}",
                        {
                            'type': 'send_notification', 'kind': 'sentinel',
                            'title': f'{urgencia}Halu Sentinel — Caso {tipo_situacion}',
                            'message': (f"Caso {caso.radicado} abierto para {anotacion.estudiante}. "
                                        f"Plazo: {fecha_limite.strftime('%d/%m %H:%M')}"),
                            'url': url_caso, 'severity': severity,
                        }
                    )
        except Exception as ws_err:
            logger.warning("WS Sentinel no disponible: %s", ws_err)
    except Exception as caso_err:
        logger.exception("Error creando CasoConvivencia para anotación %s: %s", anotacion.pk, caso_err)


@shared_task(bind=True, soft_time_limit=150, time_limit=180, max_retries=2, default_retry_delay=45)
def analizar_observacion_convivencia_task(self, anotacion_id):
    """Clasifica una anotación del observador con IA (Ley 1620) y, si es TIPO II/III,
    abre el caso de convivencia. Movido fuera del post_save para no bloquear."""
    from .models import AnotacionObservador
    try:
        anotacion = AnotacionObservador.objects.select_related(
            'institucion', 'estudiante'
        ).get(pk=anotacion_id)
    except AnotacionObservador.DoesNotExist:
        return
    if anotacion.tipo_situacion_ia is not None:
        return  # ya analizada (idempotencia)

    try:
        api_key = get_inst_google_api_key(anotacion.institucion)
        if not api_key:
            logger.warning("Institución %s sin google_api_key; se omite análisis de observación.", anotacion.institucion_id)
            return
        client = genai.Client(api_key=api_key)
        prompt = f"""
        Actúa como un experto en la Ley 1620 de 2013 y su Decreto reglamentario 1965 de 2013 (convivencia escolar, Colombia). Clasifica la situación descrita en UNA sola categoría aplicando ESTRICTAMENTE los criterios legales. Clasifica por los HECHOS, NO por el tono ni por palabras emotivas (que un estudiante esté "llorando", "triste" o que se use la palabra "acoso" NO sube por sí solo la categoría).

        Definiciones (Decreto 1965, art. 40):
        - "TIPO I": Conflictos manejados inadecuadamente y situaciones ESPORÁDICAS que inciden en el clima escolar y que NO generan daño al cuerpo o a la salud (un insulto aislado, una riña ocasional, un roce puntual). Ocurren una vez o de forma aislada.
        - "TIPO II": Situaciones de agresión escolar, ACOSO ESCOLAR (bullying) y CIBERACOSO (ciberbullying) que NO constituyan delito y que cumplan CUALQUIERA de: (a) se presentan de forma REPETIDA o SISTEMÁTICA; o (b) causan daño al cuerpo o a la salud SIN generar incapacidad. AQUÍ entran: exclusión social sostenida, burlas repetidas, difusión de stickers/memes/fotos ofensivas por redes o chats, hostigamiento continuado, agresiones físicas leves sin incapacidad.
        - "TIPO III": Situaciones de agresión escolar CONSTITUTIVAS DE PRESUNTO DELITO: contra la libertad, integridad y formación sexual (abuso/acoso sexual), o CUALQUIER otro delito penal (lesiones personales con incapacidad, porte de armas, extorsión, amenazas de muerte, pornografía infantil, etc.). SOLO se clasifica TIPO III si hay indicios de un PRESUNTO DELITO.
        - "NINGUNO": La anotación no describe una situación de convivencia (p. ej. una nota académica o positiva).

        REGLA CLAVE (no sobre-clasificar): el acoso, el ciberacoso, la exclusión social y las burlas —aunque sean graves, repetidos y afecten emocionalmente— son TIPO II mientras NO constituyan un presunto delito. Ante la duda entre TIPO II y TIPO III, elige TIPO II, salvo que exista un presunto delito claro y explícito.

        CANAL DIGITAL / CIBERACOSO: además del tipo, determina si el hecho ocurrió o se difundió por un MEDIO DIGITAL (redes sociales, WhatsApp/chats, mensajería, foros, videojuegos en línea, publicación o reenvío de fotos/videos/memes/capturas ofensivas). Marca "es_ciberacoso": true SOLO si el medio digital es parte central de los hechos descritos (no basta con que se mencione un celular de pasada). Si la situación es presencial y no hay evidencia de un canal digital, marca false.

        PROTOCOLOS OFICIALES (Decreto 1965, arts. 42-44). Para "protocolo_sugerido" usa EXACTAMENTE los pasos del protocolo del tipo que asignes, adaptados al caso concreto (menciona a los involucrados y los hechos). En cada paso importante recuerda "dejar constancia":

        PROTOCOLO TIPO I (art. 42):
        1. Reunir de inmediato a las partes y mediar pedagógicamente (exponer puntos de vista, reparar el daño, reconciliación).
        2. Fijar la solución de forma imparcial y justa; dejar constancia.
        3. Hacer seguimiento a los compromisos; si no es efectivo, escalar a Tipo II o III.

        PROTOCOLO TIPO II (art. 43):
        1. Si hay daño al cuerpo o la salud, garantizar atención inmediata en salud física y mental (remisión a EPS/entidad competente); constancia.
        2. Si se requiere restablecimiento de derechos, remitir a las autoridades administrativas (ICBF, Ley 1098); constancia.
        3. Adoptar medidas para proteger a los involucrados; constancia.
        4. Informar de INMEDIATO a los padres/acudientes de TODOS los involucrados; constancia.
        5. Generar espacios para que las partes y acudientes expongan lo ocurrido (con confidencialidad).
        6. Determinar acciones restaurativas y las consecuencias para quienes promovieron o participaron.
        7. El Presidente del Comité Escolar de Convivencia informa al comité; análisis y seguimiento (escalar a Tipo III si corresponde).
        8. Dejar constancia en acta suscrita por todos.
        9. Reportar el caso al Sistema de Información Unificado de Convivencia Escolar.

        PROTOCOLO TIPO III (art. 44) — presunto delito:
        1. Si hay daño al cuerpo o la salud, atención inmediata en salud (remisión); constancia.
        2. Informar de INMEDIATO a los padres/acudientes; constancia.
        3. El Presidente del Comité pone la situación en conocimiento de la POLICÍA NACIONAL de inmediato y por el medio más expedito (es un presunto delito); constancia.
        4. Citar al Comité Escolar de Convivencia.
        5. Informar a los participantes del comité, guardando reserva de la información sensible.
        6. Adoptar medidas inmediatas para proteger a la víctima, al presunto agresor y a quienes informaron.
        7. Reportar el caso al Sistema de Información Unificado de Convivencia Escolar.
        8. Seguimiento por el Comité, la autoridad competente y el Comité Municipal/Distrital/Departamental de Convivencia.

        Responde ÚNICAMENTE con un objeto JSON válido con esta estructura:
        {{
            "tipo_situacion": "TIPO I" | "TIPO II" | "TIPO III" | "NINGUNO",
            "justificacion": "Frase breve indicando el criterio de la Ley 1620 / Decreto 1965 por el que corresponde ese tipo.",
            "resumen": "Un resumen objetivo y conciso de los hechos.",
            "protocolo_sugerido": "Lista numerada con los pasos del protocolo oficial del tipo asignado, adaptados a este caso." | "No se requiere protocolo.",
            "requiere_revision": true | false,
            "es_ciberacoso": true | false
        }}

        Anotación: "{anotacion.descripcion}"
        """
        ok, texto = _ia_gate.generar_texto(
            anotacion.institucion, prompt, json=True,
            punto=_ia_gate.PUNTO_HALU_SENTINEL_CONVIVENCIA,
        )
        if not ok:
            raise RuntimeError(texto)
        ai_data = json.loads(texto)
        tipo_situacion = ai_data.get('tipo_situacion', 'NINGUNO').upper()
        requiere_revision = ai_data.get('requiere_revision', False)
        if tipo_situacion in ['TIPO II', 'TIPO III']:
            requiere_revision = True

        AnotacionObservador.objects.filter(pk=anotacion.pk).update(
            tipo_situacion_ia=tipo_situacion,
            analisis_ia=_sanitize_ai(ai_data.get('resumen', 'No se generó resumen.')),
            acciones_protocolo_ia=_sanitize_ai(ai_data.get('protocolo_sugerido', 'No se sugirieron acciones.')),
            requiere_revision=requiere_revision,
            es_ciberacoso=bool(ai_data.get('es_ciberacoso', False)),
        )
        if tipo_situacion in ['TIPO II', 'TIPO III']:
            _crear_caso_convivencia(anotacion, tipo_situacion, ai_data)
    except Exception as e:
        logger.error(
            "ERROR en análisis de convivencia (task) para anotación %s (intento %s): %s",
            anotacion_id, self.request.retries, e, exc_info=True,
        )
        try:
            raise self.retry(exc=e)
        except MaxRetriesExceededError:
            # Se agotaron los reintentos (Gemini y Claude fallaron, o la
            # institución no tiene ninguna API de IA configurada): no dejar
            # la anotación invisible para siempre. Se marca para revisión
            # humana — aparece en las alertas "sin clasificar" del panel de
            # convivencia en vez de perderse en silencio.
            AnotacionObservador.objects.filter(
                pk=anotacion_id, tipo_situacion_ia__isnull=True,
            ).update(requiere_revision=True)


@shared_task
def iniciar_proceso_graduacion_task(institucion_id, ultimo_grado_id, solicitado_por_id=None):
    """Ejecuta el proceso de graduación anual en segundo plano.

    Genera un boletín PDF por cada egresado y lo archiva (ArchivoHistorico).
    Antes corría síncrono en el request y podía dar timeout con grados grandes;
    ahora va por Celery. Reutiliza la lógica existente sin cambiarla.
    Notifica al usuario que lo solicitó cuando termina (o si falla).
    """
    from finanzas.models import InstitucionEducativa

    def _avisar(mensaje):
        if not solicitado_por_id:
            return
        try:
            inst = InstitucionEducativa.objects.filter(pk=institucion_id).first()
            Notificacion.objects.create(
                destinatario_id=solicitado_por_id,
                mensaje=mensaje,
                enlace=reverse('gestion_academica:proceso_graduacion'),
                institucion=inst,
            )
        except Exception:
            logger.exception("No se pudo crear la notificación de graduación (usuario %s).", solicitado_por_id)

    try:
        # Import diferido para evitar import circular (views importa tasks).
        from gestion_academica.views._main import graduar_estudiantes
        resumen = graduar_estudiantes(institucion_id, ultimo_grado_id)
        if resumen['fallidos']:
            _avisar(
                f"El proceso de graduación terminó: {resumen['graduados']} de {resumen['total']} "
                f"estudiante(s) se graduaron correctamente. No se pudo graduar a: "
                f"{', '.join(resumen['fallidos'])}. Contacta a soporte para resolver estos casos."
            )
        else:
            _avisar("El proceso de graduación anual terminó. Los boletines finales de los egresados ya quedaron archivados.")
        return f"Graduación completada (institución {institucion_id}, grado {ultimo_grado_id}): {resumen}"
    except Exception:
        # Un fallo aquí es previo/ajeno al procesamiento por estudiante (p. ej.
        # no se pudo ni consultar la lista de estudiantes) — graduar_estudiantes
        # ya no deja escapar fallos individuales de cada estudiante.
        logger.exception(
            "Error en proceso de graduación (institución %s, grado %s).",
            institucion_id, ultimo_grado_id,
        )
        _avisar("El proceso de graduación no se pudo completar. Vuelve a intentarlo o contacta a soporte si el problema continúa.")
        raise
