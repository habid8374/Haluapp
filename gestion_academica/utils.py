# gestion_academica/utils.py
from django.utils import timezone
from datetime import date, timedelta, datetime, time as datetime_time
from decimal import Decimal
from xhtml2pdf import pisa
from django.template.loader import get_template
from django.db.models import Q
from io import BytesIO
from django.core.files.base import ContentFile
from django.contrib.sites.models import Site
from django.db.models import Avg, Count
import logging
from django.urls import reverse
from django.template.loader import render_to_string
from collections import defaultdict
from .models import (
    Calificacion, ActividadCalificable, TipoActividad, 
    EscalaValorativa, RegistroAsistenciaDocente, Docente, 
    PeriodoAcademico, Estudiante, Grado, Materia, Curso,
    AnotacionObservador, RegistroAsistencia, LeccionDiaria, BloqueHorario,
    PlaneacionClase, Familiar, Deber, EntregaDeber, HistorialMatriculaAnual
)

from finanzas.models import CuentaPorCobrarEstudiante


def estudiante_en_curso_actividad(estudiante, actividad):
    """
    True si el estudiante pertenece al curso implícito (mismo grado + periodo activo)
    y a la institución de la actividad. Usado por gestion_academica y cuestionarios.
    Requiere que ``actividad.curso`` esté resuelto (p. ej. select_related('curso')).
    """
    if actividad.institucion_id != estudiante.institucion_id:
        return False
    if not getattr(estudiante, 'grado_actual_id', None):
        return False
    if estudiante.grado_actual_id != actividad.curso.grado_id:
        return False
    periodo_activo = PeriodoAcademico.objects.filter(
        activo=True, institucion=estudiante.institucion
    ).first()
    if not periodo_activo:
        return False
    return actividad.curso.periodo_academico_id == periodo_activo.pk


def actividades_calificables_accesibles_para_usuario(user):
    """
    Actividades visibles según rol (API detalle actividad interactiva, coherencia multi-tenant).
    """
    if user.is_superuser:
        return ActividadCalificable.objects.all()
    if hasattr(user, 'estudiante'):
        e = user.estudiante
        periodo = PeriodoAcademico.objects.filter(
            activo=True, institucion=e.institucion
        ).first()
        if not periodo or not getattr(e, 'grado_actual_id', None):
            return ActividadCalificable.objects.none()
        return ActividadCalificable.objects.filter(
            institucion=e.institucion,
            curso__grado_id=e.grado_actual_id,
            curso__periodo_academico=periodo,
        )
    if hasattr(user, 'docente'):
        d = user.docente
        periodo = PeriodoAcademico.objects.filter(
            activo=True, institucion=d.institucion
        ).first()
        if not periodo:
            return ActividadCalificable.objects.none()
        return ActividadCalificable.objects.filter(
            institucion=d.institucion,
            curso__docentes_asignados=d,
            curso__periodo_academico=periodo,
        )
    if getattr(user, 'institucion_asociada', None):
        return ActividadCalificable.objects.filter(institucion=user.institucion_asociada)
    return ActividadCalificable.objects.none()


def docente_asignado_a_actividad(user, actividad):
    """True si el usuario es docente asignado al curso de la actividad."""
    if not hasattr(user, 'docente'):
        return False
    return actividad.curso.docentes_asignados.filter(pk=user.docente.pk).exists()


logger = logging.getLogger(__name__)

def grado_de_estudiante_en_año(estudiante, año_escolar):
    """Grado que tuvo el estudiante en un año escolar dado, según el
    historial de matrícula (HistorialMatriculaAnual) — NO el grado_actual,
    que se sobrescribe en cada promoción y por lo tanto solo refleja el
    grado de HOY. Devuelve None si no hay registro para ese año (p. ej. un
    año anterior a la existencia de esta tabla que aún no se ha backfilleado)."""
    registro = estudiante.historial_matricula.filter(año_escolar=año_escolar).first()
    return registro.grado if registro else None


def cursos_visibles_para_estudiante(estudiante, periodo_academico, queryset=None, grado=None):
    """Cursos de un estudiante para un período, respetando énfasis/talleres
    (modalidad técnica): incluye los cursos sin énfasis (todo el grado, el
    caso normal) más los del propio énfasis del estudiante, si tiene uno.
    Usado por las distintas vistas de boletín para no duplicar el filtro.

    ``grado``: opcional — el grado a usar en vez de ``estudiante.grado_actual``.
    Necesario para generar el boletín de un período de un año anterior,
    donde el estudiante ya fue promovido y su grado_actual ya no es el que
    tenía en ese período (ver grado_de_estudiante_en_año)."""
    base = queryset if queryset is not None else Curso.objects.all()
    grado_a_usar = grado if grado is not None else estudiante.grado_actual
    return base.filter(
        Q(enfasis__isnull=True) | Q(enfasis_id=estudiante.enfasis_id),
        grado=grado_a_usar, periodo_academico=periodo_academico,
    )


def analizar_riesgo_academico_curso(curso, estudiante):
    """
    Analiza el estado de un estudiante en un curso y determina si está en riesgo.
    Versión corregida para manejar correctamente los estados de Aprobado/Reprobado.
    """
    estado_academico = calcular_estado_academico_curso(curso, estudiante)
    puntos_acumulados = estado_academico.get('nota_final_ponderada') or Decimal('0.0')
    porcentaje_evaluado = estado_academico.get('porcentaje_evaluado') or Decimal('0.0')
    
    # Obtenemos la nota mínima para aprobar de la institución (ver Paso 2)
    NOTA_OBJETIVO = getattr(curso.institucion, 'nota_minima_aprobacion', Decimal('3.0'))
    
    porcentaje_restante = Decimal('100.0') - porcentaje_evaluado
    resultado = {'estado': 'OK', 'nota_requerida': None}

    # --- INICIO DE LA CORRECCIÓN LÓGICA ---
    if porcentaje_restante <= Decimal('0.01'): # Si el curso ya está 100% evaluado
        if puntos_acumulados >= NOTA_OBJETIVO:
            resultado['estado'] = "Aprobado"
        else:
            resultado['estado'] = "Reprobado"
    else: # Si el curso aún no ha terminado
        puntos_necesarios_para_aprobar = NOTA_OBJETIVO - puntos_acumulados
        if puntos_necesarios_para_aprobar > 0:
            nota_requerida = (puntos_necesarios_para_aprobar * Decimal('100.0')) / porcentaje_restante
            resultado['nota_requerida'] = nota_requerida
            
            if nota_requerida > 5.0:
                resultado['estado'] = "Situación Crítica"
            elif nota_requerida >= NOTA_OBJETIVO:
                resultado['estado'] = "En Riesgo"
    # --- FIN DE LA CORRECCIÓN LÓGICA ---
    
    return resultado


# Estados que el dashboard docente y la API cuentan como "riesgo académico activo".
ESTADOS_RIESGO_ACADEMICO_CURSO = frozenset({"En Riesgo", "Situación Crítica"})


def analizar_riesgo_academico_en_lote(estudiantes_qs, cursos_qs):
    """
    Versión EN LOTE de ``analizar_riesgo_academico_curso``: calcula el estado de
    riesgo de todos los pares (estudiante, curso) con 2 consultas en total, en
    lugar de 2 consultas por par (con 40 alumnos × 12 materias eran ~960
    consultas por carga del dashboard del director de grupo).

    Replica exactamente la misma lógica de negocio (categorías con porcentaje,
    promedio por categoría, nota requerida sobre el porcentaje restante).

    Devuelve: dict {(estudiante_id, curso_id): {'estado': str, 'nota_requerida': Decimal|None}}
    """
    if hasattr(cursos_qs, 'select_related'):
        cursos = list(cursos_qs.select_related('institucion'))
    else:
        cursos = list(cursos_qs)
    if hasattr(estudiantes_qs, 'values_list'):
        estudiante_ids = list(estudiantes_qs.values_list('pk', flat=True))
    else:
        estudiante_ids = [e.pk for e in estudiantes_qs]

    if not cursos or not estudiante_ids:
        return {}

    curso_ids = [c.pk for c in cursos]

    # Consulta 1: todas las actividades (con su categoría) de todos los cursos.
    categorias_por_curso = defaultdict(lambda: defaultdict(list))  # curso_id -> categoria -> [act_id]
    for act in ActividadCalificable.objects.filter(
        curso_id__in=curso_ids
    ).select_related('tipo_actividad'):
        if act.tipo_actividad and act.tipo_actividad.porcentaje is not None:
            categorias_por_curso[act.curso_id][act.tipo_actividad].append(act.id)

    # Consulta 2: todas las calificaciones numéricas de todos los pares.
    notas = {}  # (estudiante_id, actividad_id) -> valor
    for est_id, act_id, valor in Calificacion.objects.filter(
        estudiante_id__in=estudiante_ids,
        actividad_calificable__curso_id__in=curso_ids,
        valor_numerico__isnull=False,
    ).values_list('estudiante_id', 'actividad_calificable_id', 'valor_numerico'):
        notas[(est_id, act_id)] = valor

    resultados = {}
    for curso in cursos:
        NOTA_OBJETIVO = getattr(curso.institucion, 'nota_minima_aprobacion', Decimal('3.0'))
        categorias = categorias_por_curso.get(curso.pk, {})
        for est_id in estudiante_ids:
            puntos_acumulados = Decimal('0.0')
            porcentaje_evaluado = Decimal('0.0')
            for categoria, act_ids in categorias.items():
                notas_categoria = [notas[(est_id, a)] for a in act_ids if (est_id, a) in notas]
                if notas_categoria:
                    promedio = sum(notas_categoria) / len(notas_categoria)
                    puntos_acumulados += promedio * (categoria.porcentaje / Decimal('100.0'))
                    porcentaje_evaluado += categoria.porcentaje

            porcentaje_restante = Decimal('100.0') - porcentaje_evaluado
            resultado = {'estado': 'OK', 'nota_requerida': None}
            if porcentaje_restante <= Decimal('0.01'):
                resultado['estado'] = "Aprobado" if puntos_acumulados >= NOTA_OBJETIVO else "Reprobado"
            else:
                puntos_necesarios = NOTA_OBJETIVO - puntos_acumulados
                if puntos_necesarios > 0:
                    nota_requerida = (puntos_necesarios * Decimal('100.0')) / porcentaje_restante
                    resultado['nota_requerida'] = nota_requerida
                    if nota_requerida > 5.0:
                        resultado['estado'] = "Situación Crítica"
                    elif nota_requerida >= NOTA_OBJETIVO:
                        resultado['estado'] = "En Riesgo"
            resultados[(est_id, curso.pk)] = resultado
    return resultados


def contar_pares_estudiante_curso_en_riesgo_academico(estudiantes_qs, cursos_qs):
    """
    Cuenta pares (estudiante, curso) en riesgo inmediato. Misma regla en vista
    web y API del docente. Usa la versión en lote (2 consultas totales).
    """
    resultados = analizar_riesgo_academico_en_lote(estudiantes_qs, cursos_qs)
    return sum(
        1 for r in resultados.values()
        if r['estado'] in ESTADOS_RIESGO_ACADEMICO_CURSO
    )


def obtener_desempeno(nota, institucion):
    """
    Busca en la base de datos la abreviatura del desempeño que corresponde
    a una nota específica para una institución dada, usando el modelo EscalaValorativa.
    """
    if nota is None or institucion is None:
        return ""
    
    # Aseguramos que la nota sea un objeto Decimal para una comparación precisa
    nota_decimal = Decimal(str(nota)).quantize(Decimal('0.01'))
    
    # Buscamos en la tabla de EscalaValorativa el rango que contenga la nota
    escala = EscalaValorativa.objects.filter(
        institucion=institucion,
        nota_minima__lte=nota_decimal, # lte = Less Than or Equal (menor o igual que)
        nota_maxima__gte=nota_decimal  # gte = Greater Than or Equal (mayor o igual que)
    ).first()

    # Si encontramos una escala que coincide, devolvemos su abreviatura. Si no, un guion.
    return escala.abreviatura if escala else "-"


def registrar_inasistencias_docentes(institucion, fecha=None):
    """
    Recorre todos los docentes de la institución y crea registros AUSENTE si no marcaron.

    Espejo de ``registrar_inasistencias_estudiantes``: solo opera sobre fechas
    pasadas (el día en curso todavía puede recibir el escaneo del docente —
    marcar ausencias prematuras sería incorrecto) y usa ``bulk_create`` con
    ``ignore_conflicts`` para tolerar llamadas concurrentes sin lanzar
    ``IntegrityError`` contra el ``unique_together`` (docente, dia).
    """
    hoy = timezone.localdate()
    if fecha is None:
        fecha = hoy
    if fecha >= hoy:
        return

    docentes = Docente.objects.filter(institucion=institucion)
    registrados = RegistroAsistenciaDocente.objects.filter(
        institucion=institucion, dia=fecha
    ).values_list("docente_id", flat=True)

    inasistentes = docentes.exclude(pk__in=registrados)

    nuevos = [
        RegistroAsistenciaDocente(
            docente=docente,
            estado=RegistroAsistenciaDocente.Estado.AUSENTE,
            dia=fecha,
            institucion=institucion,
            registrado_por=None,
        )
        for docente in inasistentes
    ]
    if nuevos:
        RegistroAsistenciaDocente.objects.bulk_create(nuevos, ignore_conflicts=True)

def registrar_inasistencias_estudiantes(institucion, fecha=None):
    """
    Marca como AUSENTE a los estudiantes activos que no tienen NINGÚN registro
    de asistencia para la fecha indicada. Espejo de
    ``registrar_inasistencias_docentes``, adaptado al modelo por curso de los
    estudiantes: crea un único registro de día (curso=None) por estudiante
    inasistente, para que los reportes diferencien "Ausente" de "Sin Registro".

    Solo opera sobre fechas pasadas: el día en curso todavía puede recibir
    escaneos, y marcar ausencias prematuras generaría registros contradictorios
    cuando el alumno llegue y se escanee. Es idempotente.
    """
    from gestion_academica.models import Estudiante, RegistroAsistencia

    hoy = timezone.localdate()
    if fecha is None:
        fecha = hoy
    # Nunca marcamos ausencias del día en curso ni de fechas futuras.
    if fecha >= hoy:
        return

    inicio = timezone.make_aware(datetime.combine(fecha, datetime_time.min))
    fin = timezone.make_aware(datetime.combine(fecha, datetime_time.max))

    estudiantes = Estudiante.objects.filter(institucion=institucion, activo=True)
    con_registro = (
        RegistroAsistencia.objects.filter(
            institucion=institucion, fecha__range=(inicio, fin)
        )
        .values_list("estudiante_id", flat=True)
        .distinct()
    )
    inasistentes = estudiantes.exclude(pk__in=con_registro)

    nuevos = [
        RegistroAsistencia(
            estudiante=estudiante,
            estado="AUSENTE",
            curso=None,
            fecha=inicio,
            fecha_solo=fecha,  # bulk_create no ejecuta save(); lo poblamos a mano
            institucion=institucion,
            registrado_por=None,
        )
        for estudiante in inasistentes
    ]
    if nuevos:
        RegistroAsistencia.objects.bulk_create(nuevos, ignore_conflicts=True)

def generar_boletin_pdf_en_memoria(estudiante, periodo):
    """
    Genera el PDF del boletín final de un estudiante para un periodo
    académico YA RESUELTO por el llamador (debe pertenecer a la misma
    institución del estudiante) y lo devuelve en memoria, sin guardarlo en
    disco. Usado por el proceso de graduación para archivar el boletín final
    del egresado.

    Reutiliza exactamente el mismo cálculo y plantilla que ``boletin_imprimible``
    (la vista que estudiantes/familias ya usan para ver sus boletines), para no
    mantener una segunda fórmula de promedios que pueda desincronizarse.
    """
    from .models import DescriptorLogro, DirectorCurso, ObservacionBoletin
    from django.db.models import Prefetch

    grado_del_periodo = grado_de_estudiante_en_año(estudiante, periodo.año_escolar) or estudiante.grado_actual

    cursos = cursos_visibles_para_estudiante(
        estudiante, periodo, grado=grado_del_periodo
    ).select_related('materia').prefetch_related(
        'materia__areaacademica_set',
        Prefetch('materia__descriptores', queryset=DescriptorLogro.objects.filter(
            periodo_academico=periodo,
        ).filter(
            Q(grado=grado_del_periodo) | Q(grado__isnull=True)
        ), to_attr='descriptores_del_periodo')
    )

    areas_data = defaultdict(lambda: {'materias': [], 'nombre': ''})
    total_puntos_ponderados_general = Decimal('0.0')
    total_ihs_general = 0

    for curso in cursos:
        area_obj = curso.materia.areaacademica_set.first()
        area_nombre = area_obj.nombre if area_obj else "Otras Materias"

        estado_academico = calcular_estado_academico_curso(curso, estudiante)
        nota_final_curso = estado_academico.get('nota_final_ponderada')

        if nota_final_curso is not None and curso.materia.intensidad_horaria_semanal > 0:
            total_puntos_ponderados_general += nota_final_curso * curso.materia.intensidad_horaria_semanal
            total_ihs_general += curso.materia.intensidad_horaria_semanal

        materia_data = {
            'nombre': curso.materia.nombre_materia,
            'nombre_L2': curso.materia.nombre_idioma_secundario or '',
            'ihs': curso.materia.intensidad_horaria_semanal,
            'calificacion': nota_final_curso,
            'desempeno': obtener_desempeno(nota_final_curso, estudiante.institucion),
            'inasistencias': RegistroAsistencia.objects.filter(estudiante=estudiante, curso=curso, estado='AUSENTE').count(),
            'descriptores': [d.descripcion for d in curso.materia.descriptores_del_periodo]
        }

        areas_data[area_nombre]['materias'].append(materia_data)
        if not areas_data[area_nombre]['nombre']:
            areas_data[area_nombre]['nombre'] = area_nombre

    boletin_data_ordenado = sorted(areas_data.values(), key=lambda x: x['nombre'])
    promedio_general = total_puntos_ponderados_general / total_ihs_general if total_ihs_general > 0 else None

    director_de_grupo = DirectorCurso.objects.select_related('docente__usuario').filter(
        grado=grado_del_periodo, periodo_academico=periodo
    ).first()

    observacion_obj = ObservacionBoletin.objects.filter(estudiante=estudiante, periodo=periodo).first()
    observaciones_texto = observacion_obj.observacion if observacion_obj else "No hay observaciones registradas para este periodo."

    context = {
        'institucion': estudiante.institucion,
        'periodo': periodo,
        'estudiante': estudiante,
        'grado_del_periodo': grado_del_periodo,
        'boletin_data': boletin_data_ordenado,
        'promedio_general': promedio_general,
        'director_de_grupo': director_de_grupo,
        'observaciones': observaciones_texto,
        'fecha_emision': timezone.now(),
        'formato_papel': 'carta',
        'es_bilingue': getattr(estudiante.institucion, 'es_bilingue', False),
    }

    template = get_template('gestion_academica/boletin_imprimible_formal.html')
    html = template.render(context)

    # Import diferido: views._main importa esta función, así que importarlo
    # arriba del módulo crearía un ciclo de importación.
    from .views._main import link_callback

    buffer = BytesIO()
    pisa_status = pisa.CreatePDF(html, dest=buffer, link_callback=link_callback)
    if pisa_status.err:
        raise Exception(f'Error al generar el PDF del boletín final para el estudiante {estudiante.pk}')

    buffer.seek(0)
    return buffer

def enviar_correo_documento_listo(solicitud):
    """
    Notifica al egresado que su documento solicitado ya está listo para descargar.
    """
    egresado = solicitud.egresado
    institucion = egresado.estudiante.institucion
    
    # Construye la URL al portal del egresado
    domain = Site.objects.get_current().domain
    protocol = 'https' # Asumimos https para producción
    portal_url = f"{protocol}://{domain}{reverse('gestion_academica:portal_egresado')}"
    
    asunto = f"Tu documento '{solicitud.tipo_documento_solicitado}' está listo"
    context = {
        'solicitud': solicitud,
        'egresado': egresado,
        'portal_url': portal_url,
    }
    
    # IMPORTANTE: Debes crear esta plantilla de correo
    html_content = render_to_string('gestion_academica/emails/documento_listo.html', context)
    
    # Lógica para encontrar el email (puedes reutilizar la de la vista de eliminar pago)
    email_destinatario = egresado.estudiante.usuario.email

    if not email_destinatario:
        logger.warning(f"No se pudo notificar a {egresado} sobre documento listo (sin email).")
        return False

    # Reutilizamos la función de envío de correo de la app 'admisiones'
    from admisiones.utils import enviar_correo_dinamico
    return enviar_correo_dinamico(
        institucion=institucion,
        asunto=asunto,
        destinatarios=[email_destinatario],
        html_content=html_content
    )

# --- HERRAMIENTAS PARA LA IA (VERSIÓN MULTI-INSTITUCIÓN DEFINITIVA) ---

def calcular_estado_academico_curso(curso, estudiante):
    """
    Función de ayuda centralizada para calcular la nota final ponderada de un
    estudiante en un curso. Esta función es utilizada por múltiples herramientas y reportes.
    """
    if not curso or not estudiante:
        return {}

    calificaciones = Calificacion.objects.filter(
        estudiante=estudiante,
        actividad_calificable__curso=curso,
        valor_numerico__isnull=False
    ).select_related('actividad_calificable__tipo_actividad')

    calificaciones_map = {cal.actividad_calificable_id: cal.valor_numerico for cal in calificaciones}
    
    nota_final_ponderada = Decimal('0.0')
    porcentaje_evaluado = Decimal('0.0')

    # Agrupamos por categoría para respetar los porcentajes
    actividades_por_categoria = defaultdict(list)
    for actividad in curso.actividades_calificables.select_related('tipo_actividad'):
        if actividad.tipo_actividad and actividad.tipo_actividad.porcentaje is not None:
            actividades_por_categoria[actividad.tipo_actividad].append(actividad)
    
    for categoria, actividades_en_categoria in actividades_por_categoria.items():
        notas_de_la_categoria = [
            calificaciones_map.get(act.id) for act in actividades_en_categoria if calificaciones_map.get(act.id) is not None
        ]
        
        if notas_de_la_categoria:
            promedio_categoria = sum(notas_de_la_categoria) / len(notas_de_la_categoria)
            porcentaje_categoria = categoria.porcentaje
            nota_final_ponderada += promedio_categoria * (porcentaje_categoria / Decimal('100.0'))
            porcentaje_evaluado += porcentaje_categoria
            
    nota_actual_promediada = (nota_final_ponderada / (porcentaje_evaluado / Decimal('100.0'))) if porcentaje_evaluado > 0 else None

    return {
        'nota_final_ponderada': nota_final_ponderada if porcentaje_evaluado > 0 else None,
        'nota_actual_promediada': nota_actual_promediada,
        'porcentaje_evaluado': porcentaje_evaluado,
    }

def obtener_promedio_materia_por_grado(materia_nombre: str, periodo_nombre: str, institucion_id: int) -> str:
    """Obtiene el rendimiento promedio de una materia en todos los grados de la institución."""
    try:
        periodo = PeriodoAcademico.objects.filter(
            nombre__icontains=periodo_nombre, institucion_id=institucion_id, activo=True
        ).first()
        if periodo is None:
            return "No pude encontrar el periodo especificado. Por favor, sé más específico."

        # Puede haber varias materias con el mismo nombre en distintos niveles
        # (ej. "Matemáticas" de Primaria y de Secundaria). Se agregan todas y se
        # muestra el nivel/grado para distinguirlas (antes .get() reventaba con
        # MultipleObjectsReturned).
        materias = Materia.objects.filter(
            nombre_materia__icontains=materia_nombre, institucion_id=institucion_id
        )
        if not materias.exists():
            return "No pude encontrar la materia especificada. Por favor, sé más específico."

        cursos = Curso.objects.filter(
            materia__in=materias, periodo_academico=periodo
        ).select_related('grado', 'materia', 'materia__nivel_escolaridad')
        if not cursos:
            return f"No se encontraron cursos para la materia '{materia_nombre}' en el periodo '{periodo_nombre}'."

        resultados = []
        for curso in cursos:
            promedio = Calificacion.objects.filter(
                actividad_calificable__curso=curso
            ).aggregate(avg=Avg('valor_numerico'))['avg']
            if promedio:
                nivel = curso.materia.nivel_escolaridad.nombre if curso.materia.nivel_escolaridad_id else ''
                etiqueta = curso.grado.nombre + (f" ({nivel})" if nivel else "")
                resultados.append(f"- {etiqueta}: Promedio de {promedio:.2f}")

        return f"Rendimiento de '{materia_nombre}' en el {periodo.nombre}:\n" + "\n".join(resultados) if resultados else "No se encontraron calificaciones para esta materia."
    except Exception as e:
        return f"Ocurrió un error: {str(e)}"

def obtener_conteo_estudiantes_por_grado(institucion_id: int) -> str:
    """Obtiene el número total de estudiantes activos en cada grado de la institución."""
    conteo = Grado.objects.filter(institucion_id=institucion_id).annotate(
        num_estudiantes=Count('estudiantes_actuales', filter=Q(estudiantes_actuales__activo=True))
    ).order_by('orden')
    
    resultados = [f"- {grado.nombre}: {grado.num_estudiantes} estudiantes" for grado in conteo]
    return "Conteo de estudiantes por grado:\n" + "\n".join(resultados)

def get_absent_students_by_grade(nombre_grado: str, institucion_id: int) -> str:
    """Obtiene una lista de los estudiantes ausentes hoy en un grado específico."""
    try:
        hoy = timezone.localdate()
        grado = Grado.objects.get(nombre__iexact=nombre_grado, institucion_id=institucion_id)
        
        estudiantes_ausentes_ids = RegistroAsistencia.objects.filter(
            fecha_solo=hoy,
            estudiante__grado_actual=grado,
            estado='AUSENTE'
        ).values_list('estudiante_id', flat=True)

        if not estudiantes_ausentes_ids:
            return f"No se registraron ausencias en {nombre_grado} el día de hoy."

        estudiantes_ausentes = Estudiante.objects.filter(pk__in=estudiantes_ausentes_ids).select_related('usuario')
        lista_nombres = [f"- {est.usuario.get_full_name()}" for est in estudiantes_ausentes]
        
        return f"Estudiantes ausentes en {nombre_grado} hoy:\n" + "\n".join(lista_nombres)
    except Grado.DoesNotExist:
        return f"No pude encontrar el grado '{nombre_grado}'. Intenta con el nombre exacto."
    except Exception as e:
        return f"Ocurrió un error al consultar la asistencia: {str(e)}"

def obtener_resumen_financiero_estudiantes(institucion_id: int) -> str:
    """
    Calcula un resumen del estado de cartera: en mora, pendientes y al día,
    contando estudiantes únicos.
    """
    try:
        # ▼▼▼ CORRECCIÓN CLAVE AQUÍ ▼▼▼
        # 1. Obtenemos una lista de los IDs de estudiantes únicos que tienen al menos UNA cuenta vencida.
        estudiantes_en_mora_ids = CuentaPorCobrarEstudiante.objects.filter(
            institucion_id=institucion_id, estado='VENCIDO'
        ).values_list('estudiante_id', flat=True).distinct()
        
        # El conteo es la longitud de esa lista de IDs únicos.
        conteo_en_mora = len(estudiantes_en_mora_ids)

        # 2. Contamos estudiantes únicos con cuentas pendientes, EXCLUYENDO a los que ya están en mora.
        conteo_pendientes = CuentaPorCobrarEstudiante.objects.filter(
            institucion_id=institucion_id, estado__in=['PENDIENTE', 'PAGADO_PARCIAL']
        ).exclude(
            estudiante_id__in=estudiantes_en_mora_ids
        ).values_list('estudiante_id', flat=True).distinct().count()
        
        # 3. Calculamos los que están "Al día"
        total_estudiantes_activos = Estudiante.objects.filter(
            institucion_id=institucion_id, activo=True
        ).count()
        
        conteo_al_dia = total_estudiantes_activos - conteo_en_mora - conteo_pendientes
        
        # 4. Formateamos la respuesta para la IA
        respuesta = (
            "Aquí tienes un resumen del estado de cartera de la institución:\n"
            f"- Estudiantes en Mora (con deudas vencidas): {conteo_en_mora}\n"
            f"- Estudiantes con Pagos Pendientes (no vencidos): {conteo_pendientes}\n"
            f"- Estudiantes completamente al Día: {conteo_al_dia}"
        )
        return respuesta
        # ▲▲▲ FIN DE LA CORRECCIÓN ▲▲▲
    except Exception as e:
        return f"Ocurrió un error al consultar las finanzas: {str(e)}"

def get_top_student_in_school(periodo_nombre: str, institucion_id: int) -> str:
    """Encuentra al estudiante con el mejor promedio de la institución en un periodo."""
    try:
        periodo = PeriodoAcademico.objects.get(nombre__icontains=periodo_nombre, institucion_id=institucion_id)
        estudiantes = Estudiante.objects.filter(institucion_id=institucion_id, activo=True, grado_actual__tipo_evaluacion='CUANTITATIVO')
        
        ranking_data = []
        for estudiante in estudiantes:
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
                ranking_data.append({'estudiante': estudiante, 'promedio': promedio})

        if not ranking_data:
            return "No se encontraron datos suficientes para calcular el ranking."

        mejor_estudiante_info = max(ranking_data, key=lambda x: x['promedio'])
        estudiante = mejor_estudiante_info['estudiante']
        promedio = mejor_estudiante_info['promedio']

        return (f"El mejor estudiante de la institución en el {periodo.nombre} es "
                f"{estudiante.usuario.get_full_name()} del grado {estudiante.grado_actual.nombre}, "
                f"con un promedio de {promedio:.2f}.")
    except PeriodoAcademico.DoesNotExist:
        return "No pude encontrar ese periodo. Por favor, sé más específico."
    except Exception as e:
        return f"Ocurrió un error al calcular el ranking: {str(e)}"

def get_observation_count_for_student(nombre_estudiante: str, institucion_id: int) -> str:
    """Cuenta las anotaciones en el observador para un estudiante específico."""
    try:
        nombres = nombre_estudiante.split()
        query = Q(institucion_id=institucion_id)
        if len(nombres) > 1:
            query &= Q(usuario__first_name__icontains=nombres[0]) & Q(usuario__last_name__icontains=nombres[-1])
        else:
            query &= Q(usuario__first_name__icontains=nombre_estudiante) | Q(usuario__last_name__icontains=nombre_estudiante)

        estudiante = Estudiante.objects.filter(query).first()
        if not estudiante:
            return f"No pude encontrar a un estudiante llamado '{nombre_estudiante}' en tu institución."
        
        conteo = AnotacionObservador.objects.filter(estudiante=estudiante).count()
        return f"El estudiante {estudiante.usuario.get_full_name()} tiene {conteo} anotaciones en el observador."
    except Exception as e:
        return f"Ocurrió un error al buscar al estudiante: {str(e)}"
    

def crear_lecciones_diarias_desde_planeacion(planeacion_id):
    """
    Toma una planeación completada y crea los registros de LeccionDiaria
    correspondientes, usando los nombres de campo correctos del modelo.
    VERSIÓN DEFINITIVA Y CORREGIDA.
    """
    try:
        planeacion = PlaneacionClase.objects.get(pk=planeacion_id)
        curso = planeacion.curso
        detalles_clase = list(planeacion.detalles_clase.all().order_by('numero_clase'))
        
        dias_de_clase = list(BloqueHorario.objects.filter(curso=curso).values_list('dia_semana', flat=True).distinct())
        if not dias_de_clase:
            return 0, "Error: El curso no tiene un horario definido. No se pueden crear las lecciones."

        lecciones_creadas = 0
        fecha_actual = timezone.now().date()
        
        while lecciones_creadas < len(detalles_clase):
            if fecha_actual.weekday() in dias_de_clase:
                
                if not LeccionDiaria.objects.filter(curso=curso, fecha=fecha_actual).exists():
                    detalle_actual = detalles_clase[lecciones_creadas]
                    
                    # --- INICIO DE LA CORRECCIÓN CLAVE ---
                    # Usamos los nombres de campo correctos de tu modelo LeccionDiaria
                    LeccionDiaria.objects.create(
                        curso=curso,
                        fecha=fecha_actual,
                        tema_tratado=detalle_actual.tema_clase,
                        resumen_clase=f"INICIO:\n{detalle_actual.actividades_inicio}\n\nDESARROLLO:\n{detalle_actual.actividades_desarrollo}\n\nCIERRE:\n{detalle_actual.actividades_cierre}",
                        creado_por=planeacion.docente.usuario, # Usamos el usuario del docente
                        institucion=planeacion.institucion
                    )
                    # --- FIN DE LA CORRECCIÓN CLAVE ---
                    lecciones_creadas += 1
            
            fecha_actual += timedelta(days=1)

        return lecciones_creadas, f"Se crearon exitosamente {lecciones_creadas} lecciones diarias."

    except PlaneacionClase.DoesNotExist:
        return 0, "Error: La planeación especificada no existe."
    except Exception as e:
        logger.error(f"Error al crear lecciones desde la planeación {planeacion_id}: {e}", exc_info=True)
        return 0, f"Error inesperado: {e}"

def obtener_resumen_cursos_docente(docente_usuario_id: int) -> str:
    """Obtiene un resumen de los cursos asignados al docente."""
    try:
        docente = Docente.objects.get(usuario_id=docente_usuario_id)
        periodo_activo = PeriodoAcademico.objects.filter(institucion=docente.institucion, activo=True).first()
        if not periodo_activo:
            return "No hay un periodo académico activo."
            
        cursos = Curso.objects.filter(docentes_asignados=docente, periodo_academico=periodo_activo).select_related('materia', 'grado')
        if not cursos.exists():
            return "Actualmente no tienes cursos asignados en el periodo activo."
            
        resultados = []
        for curso in cursos:
            num_estudiantes = Estudiante.objects.filter(grado_actual=curso.grado, activo=True).count()
            resultados.append(f"- {curso.materia.nombre_materia} en {curso.grado.nombre} ({num_estudiantes} estudiantes)")
        return "Tus cursos actuales son:\n" + "\n".join(resultados)
    except Exception as e:
        return f"Error al consultar tus cursos: {str(e)}"

def obtener_estudiantes_riesgo_docente(docente_usuario_id: int) -> str:
    """Obtiene un conteo de los estudiantes en riesgo en los cursos del docente."""
    try:
        docente = Docente.objects.get(usuario_id=docente_usuario_id)
        periodo_activo = PeriodoAcademico.objects.filter(institucion=docente.institucion, activo=True).first()
        if not periodo_activo:
            return "No hay un periodo académico activo."
        
        cursos = Curso.objects.filter(docentes_asignados=docente, periodo_academico=periodo_activo)
        total_riesgo = 0
        for curso in cursos:
            estudiantes = Estudiante.objects.filter(grado_actual=curso.grado, activo=True)
            for estudiante in estudiantes:
                riesgo = analizar_riesgo_academico_curso(curso, estudiante)
                if riesgo['estado'] in ["En Riesgo", "Situación Crítica"]:
                    total_riesgo += 1
        
        return f"Actualmente hay aproximadamente {total_riesgo} situaciones de riesgo académico en tus cursos. Te sugiero revisar el módulo de Reporte de Riesgo para más detalles."
    except Exception as e:
        return f"Error al consultar estudiantes en riesgo: {str(e)}"

def obtener_tareas_pendientes_estudiante(estudiante_usuario_id: int) -> str:
    """Obtiene las tareas pendientes y próximas a vencer del estudiante."""
    try:
        estudiante = Estudiante.objects.get(usuario_id=estudiante_usuario_id)
        periodo_activo = PeriodoAcademico.objects.filter(institucion=estudiante.institucion, activo=True).first()
        if not periodo_activo or not estudiante.grado_actual:
            return "No tienes un grado o periodo activo asignado."
            
        hoy = timezone.now().date()
        cursos = Curso.objects.filter(grado=estudiante.grado_actual, periodo_academico=periodo_activo)
        deberes = Deber.objects.filter(curso__in=cursos, fecha_entrega__gte=hoy).order_by('fecha_entrega')
        
        entregados = EntregaDeber.objects.filter(estudiante=estudiante, deber__in=deberes).values_list('deber_id', flat=True)
        
        pendientes = []
        for deber in deberes:
            if deber.id not in entregados:
                pendientes.append(f"- {deber.titulo} ({deber.curso.materia.nombre_materia}) - Vence: {deber.fecha_entrega.strftime('%Y-%m-%d')}")
        
        if not pendientes:
            return "¡Felicidades! No tienes tareas pendientes próximas."
        return "Tus tareas pendientes son:\n" + "\n".join(pendientes)
    except Exception as e:
        return f"Error al consultar tus tareas: {str(e)}"

def obtener_resumen_notas_estudiante(estudiante_usuario_id: int) -> str:
    """Obtiene un resumen de las notas actuales del estudiante."""
    try:
        estudiante = Estudiante.objects.get(usuario_id=estudiante_usuario_id)
        periodo_activo = PeriodoAcademico.objects.filter(institucion=estudiante.institucion, activo=True).first()
        if not periodo_activo or not estudiante.grado_actual:
            return "No tienes un grado o periodo activo asignado."
            
        cursos = Curso.objects.filter(grado=estudiante.grado_actual, periodo_academico=periodo_activo)
        resultados = []
        for curso in cursos:
            estado = calcular_estado_academico_curso(curso, estudiante)
            nota = estado.get('nota_final_ponderada')
            if nota is not None:
                resultados.append(f"- {curso.materia.nombre_materia}: {nota:.2f}")
        
        if not resultados:
            return "Aún no tienes calificaciones registradas en este periodo."
        return "Tus calificaciones actuales son:\n" + "\n".join(resultados)
    except Exception as e:
        return f"Error al consultar tus notas: {str(e)}"

def obtener_resumen_hijos_familiar(familiar_usuario_id: int) -> str:
    """Obtiene un resumen de los hijos asociados al familiar."""
    try:
        familiar = Familiar.objects.get(usuario_id=familiar_usuario_id)
        hijos = familiar.estudiantes_asociados.all()
        if not hijos.exists():
            return "No tienes estudiantes asociados a tu perfil."
            
        resultados = []
        for hijo in hijos:
            grado = hijo.grado_actual.nombre if hijo.grado_actual else "Sin grado"
            resultados.append(f"- {hijo.usuario.get_full_name()} (Grado: {grado})")
        return "Estudiantes a tu cargo:\n" + "\n".join(resultados)
    except Exception as e:
        return f"Error al consultar tus acudidos: {str(e)}"


def base_template_academico(request):
    """Piloto htmx: nombre de la plantilla base a extender — la parcial
    (sin sidebar/topbar) cuando la navegación viene de un enlace hx-get,
    la completa en cualquier otro caso. Compartida entre gestion_academica
    y las apps que enlazan desde el sidebar académico (simulacros,
    halu_math, mini-juegos)."""
    if request.headers.get('HX-Request') == 'true':
        return 'base_academico_partial.html'
    return 'base_academico.html'