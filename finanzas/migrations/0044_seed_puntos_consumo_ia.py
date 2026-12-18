from django.db import migrations


# Catálogo de puntos de consumo de IA: (codigo, nombre, descripcion, orden).
PUNTOS_IA = [
    ('halu_sentinel_convivencia', 'Halu Sentinel — Observador de convivencia',
     'Clasifica automáticamente las anotaciones del observador (Ley 1620) y abre casos de convivencia.', 10),
    ('analisis_bienestar_comportamiento', 'Análisis de comportamiento (Bienestar)',
     'Analiza el patrón de anotaciones de un estudiante para el panel de Bienestar.', 20),
    ('refuerzo_notas_bajas', 'Consejo de refuerzo por nota baja',
     'Genera un consejo de refuerzo cuando un estudiante saca una nota por debajo del mínimo.', 30),
    ('resumen_boletin_estudiante', 'Resumen de boletín del estudiante',
     'Redacta el párrafo descriptivo del período para el boletín.', 40),
    ('boletin_lectura_facil', 'Lectura fácil de observaciones del boletín',
     'Reescribe una observación del boletín en lectura fácil.', 50),
    ('planificador_clases_docente', 'Planificador de clases del docente',
     'Genera la planeación de una clase a partir del plan semanal del docente.', 60),
    ('malla_indicadores_ia', 'Indicadores de desempeño (malla curricular)',
     'Redacta los 4 indicadores de desempeño de un ítem de la malla curricular.', 70),
    ('malla_sugerir_evidencias', 'Sugerir distribución de evidencias (malla)',
     'Clasifica evidencias de aprendizaje por nivel de desempeño en la malla curricular.', 80),
    ('optimizador_horarios', 'Optimizador de horarios',
     'Propone una distribución de horario para un grado.', 90),
    ('deteccion_plagio_entregas', 'Detección de plagio en entregas',
     'Compara las entregas de un deber entre sí para detectar posible plagio.', 100),
    ('deberes_transcripcion_audio', 'Transcripción de audio de deberes',
     'Transcribe a texto el audio de apoyo de un deber.', 110),
    ('deberes_lectura_facil', 'Lectura fácil de deberes',
     'Reescribe la descripción de un deber en lectura fácil.', 120),
    ('traduccion_nombres_materia', 'Traducción de nombres de materias',
     'Sugiere el nombre de una materia en otro idioma (colegios bilingües).', 130),
    ('halu_steam_generar_proyecto', 'Generar proyecto STEAM con IA',
     'Redacta un proyecto STEAM completo (título, reto, hitos) a partir de un DBA.', 140),
    ('halu_math_generar_ejercicios', 'Generar ejercicios de Halu Math',
     'Genera ejercicios de opción múltiple de matemáticas para un DBA.', 150),
    ('asistente_halu_chat', 'Asistente Halu (chat)',
     'Responde preguntas de los usuarios en el chat del asistente Halu.', 160),
    ('analisis_candidatos_electorales', 'Análisis de propuestas de candidatos',
     'Analiza la propuesta electoral de un candidato estudiantil.', 170),
    ('piar_alertas_tempranas', 'Alertas tempranas de PIAR',
     'Genera una nota de alerta cuando un ajuste de PIAR no se está cumpliendo.', 180),
    ('cuestionarios_generar_preguntas', 'Generar preguntas de cuestionario',
     'Genera preguntas nuevas para un cuestionario.', 190),
    ('cuestionarios_sugerir_calificacion', 'Sugerir calificación de respuesta abierta',
     'Sugiere la calificación de una respuesta de texto libre en un cuestionario.', 200),
    ('cuestionarios_lectura_facil', 'Lectura fácil de cuestionarios',
     'Reescribe el enunciado de una pregunta en lectura fácil.', 210),
    ('cuestionarios_alt_imagen', 'Descripción de imágenes (alt-text) en cuestionarios',
     'Genera el texto alternativo de las imágenes de las preguntas.', 220),
    ('cuestionarios_audiodescripcion', 'Audiodescripción de imágenes en cuestionarios',
     'Genera una audiodescripción detallada de las imágenes de las preguntas.', 230),
    ('cuestionarios_transcripcion_audio', 'Transcripción de audio en cuestionarios',
     'Transcribe a texto el audio de las preguntas de un cuestionario.', 240),
    ('simulacros_generar_preguntas', 'Generar preguntas de Simulacros (ICFES)',
     'Genera preguntas nuevas tipo ICFES para el banco de Simulacros.', 250),
]


def crear_catalogo_y_habilitar_existentes(apps, schema_editor):
    """Siembra el catálogo de puntos de IA y, para no romper instituciones que
    ya usaban la IA en todos lados antes de este control, les marca TODOS los
    puntos como habilitados (quedan igual que antes hasta que alguien desmarque
    algo desde Configuración)."""
    PuntoConsumoIA = apps.get_model('finanzas', 'PuntoConsumoIA')
    InstitucionEducativa = apps.get_model('finanzas', 'InstitucionEducativa')

    puntos = []
    for codigo, nombre, descripcion, orden in PUNTOS_IA:
        punto, _creado = PuntoConsumoIA.objects.get_or_create(
            codigo=codigo,
            defaults={'nombre': nombre, 'descripcion': descripcion, 'orden': orden},
        )
        puntos.append(punto)

    for institucion in InstitucionEducativa.objects.all():
        institucion.puntos_ia_habilitados.set(puntos)


def eliminar_catalogo(apps, schema_editor):
    PuntoConsumoIA = apps.get_model('finanzas', 'PuntoConsumoIA')
    PuntoConsumoIA.objects.filter(codigo__in=[c for c, *_ in PUNTOS_IA]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("finanzas", "0043_puntoconsumoia_and_more"),
    ]

    operations = [
        migrations.RunPython(crear_catalogo_y_habilitar_existentes, eliminar_catalogo),
    ]
