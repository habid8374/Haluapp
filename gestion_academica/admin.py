# gestion_academica/admin.py
from django.contrib import admin, messages
from django.http import HttpResponse
# Importamos el modelo InstitucionEducativa como cadena de texto en los modelos
# pero aquí en admin.py necesitamos importarlo directamente para registrarlo
from finanzas.models import InstitucionEducativa
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from proyecto_colegio.admin_mixins import InstitucionScopedAdminMixin
from import_export.admin import ImportExportModelAdmin
from django.db.models import Q
from django.urls import path
from django.shortcuts import redirect, get_object_or_404
from django.template.response import TemplateResponse
from django.utils.html import format_html

# Importa los modelos desde tu aplicación gestion_academica
from .models import (
    Usuario, Grado, Grupo, Estudiante, Docente, Familiar, PerfilAccesibilidad,
    Materia, Enfasis, PeriodoAcademico, Curso, DirectorCurso,
    TipoActividad, ActividadCalificable, Calificacion,
    PlanCurricular, Deber, EntregaDeber, MencionReconocimiento, ArchivoPlanAcademico,
    ConfiguracionInstitucion, Noticia, EnlaceVideollamada, AreaAcademica,
    DescriptorLogro, RegistroAsistencia, Aula, BloqueHorario, Pregunta, Opcion, EscalaValorativa,
    LeccionDiaria, AnalisisRiesgo, PrediccionRiesgoEstudiante, Notificacion, AnotacionObservador,
    DisponibilidadDocente, CitaReunion, IntentoActividad, Egresado, ArchivoHistorico, SolicitudDocumento,
    EscalaCualitativa, NivelEscolaridad, DimensionDesarrollo, EvaluacionLogroPreescolar, LogroPreescolar,
    PlaneacionClase, DetalleClase,
    CasoConvivencia, InvolucradoCaso, AccionCaso,
    ConfiguracionCortePreventivo, CortePreventivo,
    ResultadoCorteEstudiante, DetalleMateriaCortePrev,
    DBAPredefinido, EventoInstitucional,
    JustificacionInasistencia,
    ProyectoSTEAM, HitoProyecto, ParticipanteProyecto, EvidenciaProyecto,
    Insignia, InsigniaObtenida,
    SimulacionSTEAM, AsignacionSimulacionSTEAM,
    RetoSTEAM,
    HistorialMatriculaAnual,
)
from import_export import resources

try:
    admin.site.unregister(Usuario)
except admin.sites.NotRegistered:
    pass

# --- Clases ModelAdmin (personalización para el panel de administración) ---

@admin.register(Usuario)
class UsuarioAdmin(InstitucionScopedAdminMixin, BaseUserAdmin):
    """
    Configuración personalizada para el modelo Usuario en el panel de administración.
    VERSIÓN ACTUALIZADA: Incluye el campo para el ID del calendario de Google.
    """
    institucion_lookup = 'institucion_asociada'

    # add_fieldsets por defecto de Django solo trae username + contraseñas;
    # lo redeclaramos para sumar los campos mínimos de este proyecto (rol e
    # institución) al crear un usuario desde el admin.
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('username', 'password1', 'password2', 'rol', 'institucion_asociada'),
        }),
    )

    # --- INICIO DE LA CORRECCIÓN CLAVE ---
    # Añadimos la nueva sección "Conexiones Externas" a tus fieldsets existentes.
    fieldsets = BaseUserAdmin.fieldsets + (
        ('Roles e Institución', {'fields': ('rol', 'institucion_asociada')}),
        ('Preferencias', {'fields': ('idioma_preferido',)}),
        ('Conexiones Externas', {'fields': ('google_calendar_id',)}),
        ('Aceptación de Política de Tratamiento de Datos', {
            'fields': (
                'acepto_tratamiento_datos',
                'fecha_aceptacion_tratamiento_datos',
                'version_politica_aceptada',
                'hash_politica_aceptada',
                'ip_aceptacion_politica',
                'user_agent_aceptacion_politica',
            ),
            'description': (
                'Registro de evidencia de la aceptación — se completa únicamente desde la '
                'pantalla de aceptación en la plataforma, nunca editable a mano. La huella '
                '(hash SHA-256) identifica el texto exacto que el usuario aceptó, incluso si '
                'la política se actualiza después.'
            ),
        }),
    )
    # --- FIN DE LA CORRECCIÓN CLAVE ---

    # ── (A) Columnas legibles · (B) búsqueda/filtros · (D) rendimiento ──
    list_display = ('username', 'nombre_completo', 'email', 'rol_badge', 'activo_icon', 'ultimo_acceso')
    list_display_links = ('username', 'nombre_completo')
    list_filter = BaseUserAdmin.list_filter + (
        'rol', 'institucion_asociada', 'acepto_tratamiento_datos',
        ('last_login', admin.DateFieldListFilter),
    )
    # Buscar también por documento del perfil (estudiante/docente/familiar).
    search_fields = (
        'username', 'email', 'first_name', 'last_name',
        'estudiante__documento_identidad', 'docente__documento_identidad', 'familiar__documento_identidad',
    )
    date_hierarchy = 'date_joined'
    # (D) Rendimiento: evita N+1 por institución y no cuenta el total completo.
    list_select_related = ('institucion_asociada',)
    list_per_page = 30
    show_full_result_count = False

    # Paleta de color por rol (chip legible de un vistazo).
    _ROL_COLORES = {
        'docente': '#1d4ed8', 'estudiante': '#16a34a', 'familiar': '#6b7280',
        'coordinador': '#7c3aed', 'rector': '#ea580c', 'admin_institucion': '#ea580c',
        'administrador': '#ea580c', 'psicologo': '#0e7490', 'secretaria': '#0d9488',
    }

    @admin.display(description='Nombre completo', ordering='first_name')
    def nombre_completo(self, obj):
        return obj.get_full_name() or obj.username

    @admin.display(description='Rol', ordering='rol')
    def rol_badge(self, obj):
        color = self._ROL_COLORES.get(obj.rol, '#334155')
        return format_html(
            '<span style="background:{};color:#fff;padding:2px 9px;border-radius:11px;'
            'font-size:11px;font-weight:600;white-space:nowrap;">{}</span>',
            color, obj.get_rol_display(),
        )

    @admin.display(description='Activo', boolean=True, ordering='is_active')
    def activo_icon(self, obj):
        return obj.is_active

    @admin.display(description='Último acceso', ordering='last_login')
    def ultimo_acceso(self, obj):
        if not obj.last_login:
            return format_html('<span style="color:#9ca3af;">Nunca</span>')
        return obj.last_login.strftime('%d/%m/%Y %H:%M')

    def get_list_display(self, request):
        """El superusuario ve además institución y si es staff."""
        base = list(self.list_display)
        if request.user.is_superuser:
            base.insert(3, 'institucion_asociada')
            base.append('is_staff')
        return base

    # ── (C) Acciones masivas ──
    actions = ['activar_usuarios', 'desactivar_usuarios',
               'exportar_usuarios_excel', 'exportar_usuarios_csv',
               'enviar_reset_password']

    @admin.action(description='Activar usuarios seleccionados')
    def activar_usuarios(self, request, queryset):
        n = queryset.update(is_active=True)
        self.message_user(request, f'{n} usuario(s) activado(s).', messages.SUCCESS)

    @admin.action(description='Desactivar usuarios seleccionados')
    def desactivar_usuarios(self, request, queryset):
        # Nunca desactivarse a sí mismo ni a superusuarios (seguridad).
        qs = queryset.exclude(pk=request.user.pk).exclude(is_superuser=True)
        n = qs.update(is_active=False)
        self.message_user(request, f'{n} usuario(s) desactivado(s).', messages.SUCCESS)

    def _filas_export(self, queryset):
        cols = ['Usuario', 'Correo', 'Nombre', 'Apellidos', 'Rol', 'Institución', 'Activo', 'Último acceso', 'Fecha de ingreso']
        yield cols
        for u in queryset.select_related('institucion_asociada'):
            yield [
                u.username, u.email or '', u.first_name or '', u.last_name or '',
                u.get_rol_display(), str(u.institucion_asociada or ''),
                'Sí' if u.is_active else 'No',
                u.last_login.strftime('%Y-%m-%d %H:%M') if u.last_login else 'Nunca',
                u.date_joined.strftime('%Y-%m-%d') if u.date_joined else '',
            ]

    @admin.action(description='Exportar seleccionados a Excel')
    def exportar_usuarios_excel(self, request, queryset):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        wb = Workbook(); ws = wb.active; ws.title = 'Usuarios'
        for i, fila in enumerate(self._filas_export(queryset)):
            ws.append(fila)
            if i == 0:
                for c in ws[1]:
                    c.font = Font(bold=True, color='FFFFFF')
                    c.fill = PatternFill(start_color='0F3460', end_color='0F3460', fill_type='solid')
        resp = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        resp['Content-Disposition'] = 'attachment; filename="usuarios.xlsx"'
        wb.save(resp)
        return resp

    @admin.action(description='Exportar seleccionados a CSV')
    def exportar_usuarios_csv(self, request, queryset):
        import csv
        resp = HttpResponse(content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = 'attachment; filename="usuarios.csv"'
        resp.write('﻿')  # BOM para que Excel abra bien los acentos
        w = csv.writer(resp)
        for fila in self._filas_export(queryset):
            w.writerow(fila)
        return resp

    @admin.action(description='Enviar enlace para restablecer contraseña')
    def enviar_reset_password(self, request, queryset):
        """Envía el correo de restablecimiento con el canal de correo de CADA
        institución (regla multi-institución), reutilizando HaluPasswordResetForm."""
        from gestion_academica.forms import HaluPasswordResetForm
        enviados, sin_correo = 0, 0
        for u in queryset:
            if not u.email:
                sin_correo += 1
                continue
            try:
                form = HaluPasswordResetForm({'email': u.email})
                if form.is_valid():
                    form.save(
                        request=request,
                        use_https=request.is_secure(),
                        subject_template_name='registration/password_reset_subject.txt',
                        email_template_name='registration/password_reset_email.html',
                    )
                    enviados += 1
            except Exception:
                pass
        msg = f'Enlaces de restablecimiento enviados: {enviados}.'
        if sin_correo:
            msg += f' {sin_correo} sin correo (omitidos).'
        self.message_user(request, msg, messages.SUCCESS)

    def get_queryset(self, request):
        """Además del filtro por institución del mixin, un usuario staff
        de un colegio NUNCA debe ver superusuarios de la plataforma."""
        qs = super().get_queryset(request)
        if not request.user.is_superuser:
            qs = qs.exclude(is_superuser=True)
        return qs

    def get_readonly_fields(self, request, obj=None):
        ro = list(super().get_readonly_fields(request, obj))
        # El registro de aceptación de la política es evidencia — jamás editable a mano,
        # ni siquiera para el superusuario. Solo lo escribe la vista de aceptación.
        for campo in (
            'acepto_tratamiento_datos',
            'fecha_aceptacion_tratamiento_datos',
            'version_politica_aceptada',
            'hash_politica_aceptada',
            'ip_aceptacion_politica',
            'user_agent_aceptacion_politica',
        ):
            if campo not in ro:
                ro.append(campo)
        if not request.user.is_superuser:
            for campo in ('is_staff', 'is_superuser', 'groups', 'user_permissions', 'rol'):
                if campo not in ro:
                    ro.append(campo)
        return ro

    def save_model(self, request, obj, form, change):
        """Un no-superusuario jamás puede crear/guardar un superusuario."""
        if not request.user.is_superuser:
            obj.is_superuser = False
        super().save_model(request, obj, form, change)

@admin.register(NivelEscolaridad)
class NivelEscolaridadAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    # ✅ Se añade el nuevo campo a la lista
    list_display = ('nombre', 'institucion', 'orden', 'valor_inscripcion_estandar', 'valor_matricula_estandar', 'valor_pension_estandar')
    list_filter = ('institucion',)
    search_fields = ('nombre',)
    ordering = ('orden',)    

@admin.register(Grado)
class GradoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'nivel_escolaridad', 'institucion', 'orden', 'tipo_evaluacion')
    search_fields = ('nombre', 'nivel_escolaridad__nombre') 
    list_filter = ('institucion', 'tipo_evaluacion', 'nivel_escolaridad')
    ordering = ('institucion', 'orden',)
    raw_id_fields = ('institucion', 'nivel_escolaridad')

    # ✅ SE ELIMINÓ EL FIELDSET "Valores Financieros Estándar"
    fieldsets = (
        (None, {
            'fields': ('nombre', 'nivel_escolaridad', 'institucion')
        }),
        ('Configuración Académica', {
            'fields': ('orden', 'siguiente_grado', 'tipo_evaluacion', 'simat_grado_id')
        }),
    )

@admin.register(Grupo)
class GrupoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'grado', 'jornada', 'sede', 'institucion', 'activo')
    search_fields = ('nombre', 'grado__nombre')
    list_filter = ('institucion', 'jornada', 'activo', 'grado')
    raw_id_fields = ('institucion', 'grado', 'sede')


@admin.register(PerfilAccesibilidad)
class PerfilAccesibilidadAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('estudiante', 'institucion', 'activo', 'font', 'contrast', 'dyslexia', 'tiempo_extra_pct')
    list_filter = ('institucion', 'activo', 'font', 'contrast', 'dyslexia')
    search_fields = ('estudiante__usuario__first_name', 'estudiante__usuario__last_name', 'estudiante__documento_identidad')
    raw_id_fields = ('estudiante', 'institucion')


@admin.register(EscalaCualitativa)
class EscalaCualitativaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre_escala', 'abreviatura', 'institucion', 'orden')
    list_filter = ('institucion',)
    search_fields = ('nombre_escala', 'abreviatura')
    
@admin.register(Estudiante)
class EstudianteAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('usuario_nombre', 'codigo_estudiante', 'grado_actual', 'enfasis', 'sexo', 'institucion',  'activo') # <-- 'sexo' añadido para vista rápida
    search_fields = ('usuario__username', 'usuario__first_name', 'usuario__last_name', 'codigo_estudiante', 'documento_identidad')
    list_filter = ('grado_actual', 'enfasis', 'institucion', 'sexo', 'departamento') # <-- 'sexo' y 'departamento' añadidos como filtros
    ordering = ('institucion', 'grado_actual', 'usuario__last_name', 'usuario__first_name')
    raw_id_fields = ('usuario', 'grado_actual', 'institucion')
    filter_horizontal = ('descuentos',)
    actions = ['asignar_enfasis_masivo']

    # --- fieldsets para organizar el formulario de edición ---
    fieldsets = (
        ('Información de Usuario y Académica', {
            'fields': ('usuario', 'codigo_estudiante', 'grado_actual', 'grupo', 'enfasis', 'institucion')
        }),
        ('Identificación Personal', {
            'fields': ('tipo_documento', 'documento_identidad', 'fecha_nacimiento', 'lugar_nacimiento', 'sexo', 'direccion')
        }),
        ('Datos de Salud', {
            'fields': ('grupo_sanguineo', 'eps', 'discapacidad'),
            'classes': ('collapse',),
        }),
        ('Datos de Procedencia', {
            'fields': ('colegio_procedencia', 'municipio_ciudad', 'departamento'),
            'classes': ('collapse',),
        }),
        ('Información Financiera', {
            'fields': ('valor_matricula', 'valor_mensualidad', 'descuentos'),
            'classes': ('collapse',),
        }),
    )

    def usuario_nombre(self, obj):
        # Esta función tuya es perfecta, se queda igual
        return obj.usuario.get_full_name() or obj.usuario.username
    usuario_nombre.admin_order_field = 'usuario__last_name'
    usuario_nombre.short_description = 'Nombre del Estudiante'

    # --- Asignación masiva de Énfasis / Taller (modalidad técnica) ---
    # Selecciona varios estudiantes en la lista (ej. todos los de 10° o 11°)
    # y aplica el mismo énfasis a todos de una vez.
    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'asignar-enfasis/',
                self.admin_site.admin_view(self.asignar_enfasis_view),
                name='gestion_academica_estudiante_asignar_enfasis',
            ),
        ]
        return custom_urls + urls

    @admin.action(description='Asignar énfasis / taller a los seleccionados')
    def asignar_enfasis_masivo(self, request, queryset):
        ids = list(queryset.values_list('pk', flat=True))
        request.session['enfasis_masivo_ids'] = ids
        return redirect('admin:gestion_academica_estudiante_asignar_enfasis')

    def asignar_enfasis_view(self, request):
        ids = request.session.get('enfasis_masivo_ids') or []
        institucion = getattr(request.user, 'institucion_asociada', None)

        # Igual que el resto del mixin: el superusuario ve todo, un usuario de
        # institución solo sus propios estudiantes (aunque los ids vinieran
        # manipulados, esto los recorta a su colegio).
        estudiantes_qs = Estudiante.objects.filter(pk__in=ids).select_related('usuario', 'grado_actual')
        if not request.user.is_superuser:
            if institucion is None:
                estudiantes_qs = estudiantes_qs.none()
            else:
                estudiantes_qs = estudiantes_qs.filter(institucion=institucion)

        enfasis_qs = Enfasis.objects.filter(activo=True)
        if not request.user.is_superuser and institucion is not None:
            enfasis_qs = enfasis_qs.filter(institucion=institucion)
        elif not request.user.is_superuser:
            enfasis_qs = enfasis_qs.none()

        if not estudiantes_qs.exists():
            messages.error(request, 'No hay estudiantes válidos seleccionados (o la selección expiró). Vuelve a seleccionarlos en la lista.')
            return redirect('admin:gestion_academica_estudiante_changelist')

        if request.method == 'POST':
            enfasis_id = request.POST.get('enfasis_id')
            if not enfasis_id:
                messages.error(request, 'Debes elegir un énfasis.')
            else:
                enfasis_obj = get_object_or_404(enfasis_qs, pk=enfasis_id)
                actualizados = estudiantes_qs.update(enfasis=enfasis_obj)
                messages.success(request, f'Énfasis "{enfasis_obj}" asignado a {actualizados} estudiante(s).')
                request.session.pop('enfasis_masivo_ids', None)
                return redirect('admin:gestion_academica_estudiante_changelist')

        context = {
            **self.admin_site.each_context(request),
            'title': 'Asignar énfasis / taller a los seleccionados',
            'estudiantes': estudiantes_qs.order_by('usuario__last_name'),
            'enfasis_disponibles': enfasis_qs.order_by('nombre'),
            'opts': self.model._meta,
        }
        return TemplateResponse(request, 'admin/gestion_academica/estudiante/asignar_enfasis.html', context)


@admin.register(HistorialMatriculaAnual)
class HistorialMatriculaAnualAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('estudiante', 'año_escolar', 'grado', 'grupo', 'origen', 'confianza_backfill', 'institucion')
    search_fields = ('estudiante__usuario__first_name', 'estudiante__usuario__last_name', 'estudiante__documento_identidad')
    list_filter = ('año_escolar', 'origen', 'confianza_backfill', 'institucion')
    ordering = ('-año_escolar', 'estudiante__usuario__last_name')
    raw_id_fields = ('estudiante', 'grado', 'grupo', 'institucion')
    readonly_fields = ('origen', 'fecha_registro')


class RegistroAsistenciaResource(resources.ModelResource):
    def get_queryset(self):
        request = self.context.get('request')
        qs = super().get_queryset()
        if request and getattr(request.user, 'institucion_asociada', None):
            return qs.filter(institucion=request.user.institucion_asociada)
        return qs.none()

    class Meta:
        model = RegistroAsistencia
        fields = (
            'id',
            'fecha',
            'estudiante__usuario__first_name',
            'estudiante__usuario__last_name',
            'curso__materia__nombre_materia',
            'curso__grado__nombre',
            'aula__nombre',
            'estado',
            'registrado_por__username'
        )
        export_order = fields   

@admin.register(RegistroAsistencia)
class RegistroAsistenciaAdmin(InstitucionScopedAdminMixin, ImportExportModelAdmin):
    resource_class = RegistroAsistenciaResource
    list_display = ('fecha', 'estudiante', 'curso', 'aula', 'estado', 'registrado_por')
    list_filter = ('fecha_solo', 'estado', 'curso__grado', 'curso', 'aula')
    search_fields = (
        'estudiante__usuario__username',
        'estudiante__usuario__first_name',
        'estudiante__usuario__last_name'
    )
    date_hierarchy = 'fecha_solo'
    autocomplete_fields = ['estudiante', 'curso', 'registrado_por']

@admin.register(JustificacionInasistencia)
class JustificacionInasistenciaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('estudiante', 'fecha_inicio', 'fecha_fin', 'motivo', 'estado_revision', 'revisado_por')
    list_filter = ('estado_revision', 'motivo', 'institucion')
    search_fields = (
        'estudiante__usuario__username',
        'estudiante__usuario__first_name',
        'estudiante__usuario__last_name',
    )
    date_hierarchy = 'creado_en'
    autocomplete_fields = ['estudiante', 'revisado_por']

@admin.register(Docente)
class DocenteAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = (
        'usuario_nombre',
        'codigo_docente',
        'modalidad_liquidacion',
        'valor_hora_docencia',
        'especialidad',
        'institucion',
    )
    search_fields = ('usuario__username', 'usuario__first_name', 'usuario__last_name', 'codigo_docente')
    list_filter = ('institucion', 'modalidad_liquidacion', 'especialidad')
    ordering = ('institucion', 'usuario__last_name', 'usuario__first_name')
    raw_id_fields = ('usuario', 'institucion')
    fieldsets = (
        (None, {
            'fields': ('usuario', 'institucion', 'codigo_docente', 'documento_identidad', 'especialidad'),
        }),
        ('Liquidación (referencia)', {
            'fields': ('modalidad_liquidacion', 'valor_hora_docencia'),
            'description': 'Por horas: use valor hora para estimados en exportaciones. Salario fijo: control de asistencia sin cálculo automático de pago.',
        }),
        ('Firma para documentos (diplomas, menciones)', {
            'fields': ('firma_docente',),
            'description': 'Sube una imagen de la firma (fondo transparente o blanco, PNG/JPG). '
                           'Se usará en los diplomas de mención de honor que otorgue este docente.',
        }),
        ('Otros', {
            'classes': ('collapse',),
            'fields': ('dashboard_layout',),
        }),
    )

    def usuario_nombre(self, obj):
        return obj.usuario.get_full_name() if obj.usuario else obj.usuario.username
    usuario_nombre.admin_order_field = 'usuario__last_name'
    usuario_nombre.short_description = 'Nombre del Docente'

@admin.register(Familiar)
class FamiliarAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    # Definimos las columnas que queremos mostrar
    list_display = ('usuario_nombre', 'email_contacto', 'parentesco', 'telefono')
    search_fields = ('usuario__first_name', 'usuario__last_name', 'usuario__email', 'telefono')
    filter_horizontal = ('estudiantes_asociados',)
    raw_id_fields = ('usuario',)
    
    def get_urls(self):
        urls = super().get_urls()
        # Esta lógica para el botón 'add' personalizado se mantiene igual
        custom_urls = [
            path('add/', self.admin_site.admin_view(self.add_view), name='gestion_academica_familiar_add'),
        ]
        return custom_urls + urls

    def add_view(self, request, form_url='', extra_context=None):
        return redirect('gestion_academica:crear_familiar')

    # ===============================================================
    # INICIO DE LA CORRECCIÓN: AÑADIMOS LAS FUNCIONES QUE FALTABAN
    # ===============================================================
    @admin.display(description='Nombre del Familiar', ordering='usuario__last_name')
    def usuario_nombre(self, obj):
        """Devuelve el nombre completo del usuario asociado al familiar."""
        if obj.usuario:
            return obj.usuario.get_full_name()
        return "N/A"

    @admin.display(description='Email de Contacto')
    def email_contacto(self, obj):
        """Devuelve el email del usuario asociado."""
        if obj.usuario:
            return obj.usuario.email
        return "N/A"

# --- PASO 1: Definimos el Inline para las Materias ---
# Esto le dice a Django: "Quiero mostrar una tabla para editar Materias".
class MateriaInline(admin.TabularInline):
    model = Materia
    
    # Mostramos solo los campos más relevantes en la tabla para no saturar
    fields = ('nombre_materia', 'codigo_materia', 'intensidad_horaria_semanal')
    
    extra = 1  # Muestra 1 fila en blanco para añadir una nueva materia fácilmente.
    
    # Usamos autocomplete_fields aquí también si la lista de instituciones es grande.
    raw_id_fields = ('institucion',) # Opcional aquí, usualmente no se necesita en el inline.


# --- PASO 2: Modificamos el Admin del Área para USAR el Inline ---
# Aquí le decimos a Django: "Cuando alguien edite un Área, muestra la tabla de Materias debajo".    


@admin.register(Materia)
class MateriaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre_materia', 'nivel_escolaridad', 'codigo_materia', 'institucion')
    search_fields = ('nombre_materia', 'codigo_materia')
    list_filter = ('nivel_escolaridad', 'institucion')
    ordering = ('institucion', 'nivel_escolaridad__orden', 'nombre_materia',)
    raw_id_fields = ('institucion',)

@admin.register(Enfasis)
class EnfasisAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'institucion', 'activo')
    search_fields = ('nombre',)
    list_filter = ('institucion', 'activo')
    ordering = ('institucion', 'nombre',)
    raw_id_fields = ('institucion',)

class HitoProyectoInline(admin.TabularInline):
    model = HitoProyecto
    extra = 0

class ParticipanteProyectoInline(admin.TabularInline):
    model = ParticipanteProyecto
    extra = 0
    raw_id_fields = ('estudiante',)

class EvidenciaProyectoInline(admin.TabularInline):
    model = EvidenciaProyecto
    extra = 0

@admin.register(ProyectoSTEAM)
class ProyectoSTEAMAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('titulo', 'curso', 'estado', 'institucion', 'creado_en')
    search_fields = ('titulo',)
    list_filter = ('institucion', 'estado')
    ordering = ('-creado_en',)
    raw_id_fields = ('institucion', 'curso', 'actividad_calificable')
    inlines = [HitoProyectoInline, ParticipanteProyectoInline, EvidenciaProyectoInline]

@admin.register(Insignia)
class InsigniaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'institucion', 'activo')
    search_fields = ('nombre',)
    list_filter = ('institucion', 'activo')
    ordering = ('institucion', 'nombre',)
    raw_id_fields = ('institucion',)

@admin.register(InsigniaObtenida)
class InsigniaObtenidaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    CAMPOS_AUTOR = ('creado_por', 'registrado_por', 'publicado_por', 'generado_por', 'otorgada_por')
    list_display = ('insignia', 'estudiante', 'proyecto', 'fecha_obtenida', 'institucion')
    search_fields = ('insignia__nombre', 'estudiante__usuario__first_name', 'estudiante__usuario__last_name')
    list_filter = ('institucion',)
    ordering = ('-fecha_obtenida',)
    raw_id_fields = ('institucion', 'insignia', 'estudiante', 'proyecto')

@admin.register(SimulacionSTEAM)
class SimulacionSTEAMAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    """El catálogo público (institucion vacío, es_publica=True) lo cura el
    propietario de la plataforma (superusuario, único que ve filas sin
    institución vía InstitucionScopedAdminMixin). Un colegio puede tener,
    además, sus propias simulaciones privadas."""
    list_display = ('titulo', 'area', 'es_publica', 'institucion', 'activo')
    search_fields = ('titulo',)
    list_filter = ('area', 'es_publica', 'activo')
    ordering = ('area', 'titulo')
    raw_id_fields = ('institucion',)

@admin.register(AsignacionSimulacionSTEAM)
class AsignacionSimulacionSTEAMAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('simulacion', 'curso', 'institucion', 'fecha_limite', 'creado_en')
    search_fields = ('simulacion__titulo',)
    list_filter = ('institucion',)
    ordering = ('-creado_en',)
    raw_id_fields = ('institucion', 'simulacion', 'curso', 'actividad_calificable')

@admin.register(RetoSTEAM)
class RetoSTEAMAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    """El catálogo público (institucion vacío, es_publica=True) lo cura el
    propietario de la plataforma, mismo patrón que SimulacionSTEAMAdmin."""
    list_display = ('titulo', 'categoria', 'es_publica', 'institucion', 'activo')
    search_fields = ('titulo',)
    list_filter = ('categoria', 'es_publica', 'activo')
    ordering = ('categoria', 'titulo')
    raw_id_fields = ('institucion',)

@admin.register(PeriodoAcademico)
class PeriodoAcademicoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'año_escolar', 'fecha_inicio', 'fecha_fin', 'activo', 'institucion')
    search_fields = ('nombre', 'año_escolar')
    list_filter = ('activo', 'año_escolar', 'institucion')
    ordering = ('institucion', '-año_escolar', '-fecha_inicio')
    raw_id_fields = ('institucion',)

@admin.register(Curso)
class CursoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('materia', 'grado', 'periodo_academico', 'institucion')
    search_fields = ('materia__nombre_materia', 'grado__nombre', 'periodo_academico__nombre')
    list_filter = ('periodo_academico', 'grado', 'materia', 'institucion')
    ordering = ('institucion', 'periodo_academico', 'grado', 'materia')
    filter_horizontal = ('docentes_asignados',)
    raw_id_fields = ('materia', 'grado', 'periodo_academico', 'institucion')

@admin.register(DirectorCurso)
class DirectorCursoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('docente', 'grado', 'periodo_academico', 'institucion')
    search_fields = ('docente__usuario__first_name', 'docente__usuario__last_name', 'grado__nombre')
    list_filter = ('periodo_academico', 'grado', 'institucion')
    ordering = ('institucion', 'periodo_academico', 'grado')
    raw_id_fields = ('docente', 'grado', 'periodo_academico', 'institucion')

@admin.register(TipoActividad)
class TipoActividadAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    # ✅ Se añade 'orden' a la lista de columnas a mostrar
    list_display = ('nombre', 'porcentaje', 'orden', 'institucion')
    
    search_fields = ('nombre',)
    list_filter = ('institucion',)
    
    # Ahora que 'orden' está en list_display, esta línea es válida
    list_editable = ('porcentaje', 'orden') 
    
    ordering = ('orden',) 
    raw_id_fields = ('institucion',)
    
@admin.register(ActividadCalificable)
class ActividadCalificableAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    search_fields = ('titulo', 'curso__materia__nombre_materia', 'curso__grado__nombre')
    list_filter = ('curso__periodo_academico', 'curso__grado', 'tipo_actividad', 'institucion')
    ordering = ('institucion', 'curso__periodo_academico', 'curso__grado', 'curso__materia', '-fecha_publicacion')
    raw_id_fields = ('curso', 'tipo_actividad', 'institucion')

@admin.register(Calificacion)
class CalificacionAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('estudiante', 'actividad_calificable', 'valor_numerico', 'valor_cualitativo', 'fecha_registro', 'registrada_por', 'institucion')
    search_fields = ('estudiante__usuario__username', 'actividad_calificable__titulo')
    list_filter = ('actividad_calificable__curso__periodo_academico', 'actividad_calificable__curso__grado', 'registrada_por', 'institucion')
    ordering = ('institucion', 'actividad_calificable__curso__periodo_academico', 'actividad_calificable__curso__grado', 'estudiante__usuario__last_name', '-fecha_registro')
    raw_id_fields = ('estudiante', 'actividad_calificable', 'registrada_por', 'institucion')

@admin.register(PlanCurricular)
class PlanCurricularAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'grado_asociado', 'materia_asociada', 'periodo_academico_asociado', 'fecha_publicacion', 'creado_por', 'institucion')
    search_fields = ('nombre', 'grado_asociado__nombre', 'materia_asociada__nombre_materia')
    list_filter = ('grado_asociado', 'materia_asociada', 'periodo_academico_asociado', 'institucion')
    ordering = ('institucion', '-fecha_publicacion', 'nombre')
    raw_id_fields = ('grado_asociado', 'materia_asociada', 'periodo_academico_asociado', 'creado_por', 'institucion')

@admin.register(Deber)
class DeberAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('titulo', 'curso', 'fecha_asignacion', 'fecha_entrega', 'institucion')
    search_fields = ('titulo', 'curso__materia__nombre_materia', 'curso__grado__nombre')
    list_filter = ('curso__periodo_academico', 'curso__grado', 'institucion')
    ordering = ('institucion', 'curso__periodo_academico', 'curso__grado', '-fecha_entrega')
    raw_id_fields = ('curso', 'institucion')

@admin.register(EntregaDeber)
class EntregaDeberAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('deber', 'estudiante', 'fecha_entrega_real', 'calificacion_obtenida', 'institucion')
    search_fields = ('deber__titulo', 'estudiante__usuario__username')
    list_filter = ('deber__curso__periodo_academico', 'deber__curso__grado', 'institucion')
    ordering = ('institucion', 'deber__curso__periodo_academico', 'deber__curso__grado', '-fecha_entrega_real')
    raw_id_fields = ('deber', 'estudiante', 'institucion')

@admin.register(MencionReconocimiento)
class MencionReconocimientoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('estudiante', 'tipo', 'fecha_otorgamiento', 'otorgado_por', 'institucion')
    search_fields = ('estudiante__usuario__username', 'tipo', 'descripcion')
    list_filter = ('tipo', 'fecha_otorgamiento', 'institucion')
    ordering = ('institucion', '-fecha_otorgamiento', 'estudiante__usuario__last_name')
    raw_id_fields = ('estudiante', 'curso', 'periodo', 'otorgado_por', 'institucion')

@admin.register(ArchivoPlanAcademico)
class ArchivoPlanAcademicoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre_archivo_descriptivo', 'tipo_documento', 'curso_asociado', 'materia_asociada', 'fecha_subida', 'subido_por', 'institucion')
    search_fields = ('nombre_archivo_descriptivo', 'tipo_documento', 'curso_asociado__materia__nombre_materia')
    list_filter = ('tipo_documento', 'curso_asociado__periodo_academico', 'institucion')
    ordering = ('institucion', '-fecha_subida', 'nombre_archivo_descriptivo')
    raw_id_fields = ('curso_asociado', 'materia_asociada', 'subido_por', 'institucion')

@admin.register(ConfiguracionInstitucion)
class ConfiguracionInstitucionAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    institucion_lookup = 'institucion_principal'
    list_display = ('institucion_principal', 'nombre_institucion', 'lema_institucion', 'telefono_contacto', 'email_contacto')
    search_fields = ('institucion_principal__nombre', 'nombre_institucion', 'lema_institucion')
    raw_id_fields = ('institucion_principal',) # Siempre usa raw_id_fields para OneToOneField que es primary_key

@admin.register(EnlaceVideollamada)
class EnlaceVideollamadaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    """
    Personalización del panel de admin para los enlaces de videollamada.
    """
    list_display = ('titulo', 'curso', 'url')
    list_filter = ('curso__grado', 'curso__materia')
    search_fields = ('titulo', 'curso__materia__nombre_materia')
    autocomplete_fields = ['curso'] # Facilita la selección del curso    

    def has_add_permission(self, request):
        if request.user.is_superuser:
            return True # Superusuarios pueden añadir si lo necesitan
        if hasattr(request.user, 'institucion_asociada') and request.user.institucion_asociada:
            # Solo permite añadir si NO existe ya una configuración para SU institución
            return not ConfiguracionInstitucion.objects.filter(institucion_principal=request.user.institucion_asociada).exists()
        return False # Otros usuarios no pueden añadir

@admin.register(Noticia)
class NoticiaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('titulo', 'tipo', 'banner_activo', 'audiencia', 'fecha_expiracion_banner', 'fecha_publicacion', 'institucion')
    search_fields = ('titulo', 'contenido')
    list_filter = ('tipo', 'mostrar_banner', 'audiencia', 'fecha_publicacion', 'institucion')
    ordering = ('institucion', '-fecha_publicacion',)
    raw_id_fields = ('publicado_por', 'institucion')
    actions = ['activar_banner', 'desactivar_banner']

    fieldsets = (
        ('Contenido', {
            'fields': ('titulo', 'contenido', 'imagen_destacada', 'institucion', 'publicado_por'),
        }),
        ('Configuración del Banner', {
            'fields': ('tipo', 'mostrar_banner', 'audiencia', 'fecha_expiracion_banner'),
            'description': 'Los tipos Urgente y Evento pueden mostrarse como banner flotante.',
        }),
    )

    @admin.display(boolean=True, description='Banner activo')
    def banner_activo(self, obj):
        from django.utils import timezone
        if not obj.mostrar_banner:
            return False
        if obj.fecha_expiracion_banner and obj.fecha_expiracion_banner < timezone.now().date():
            return False
        return True

    @admin.action(description='Activar / reactivar banner para seleccionados')
    def activar_banner(self, request, queryset):
        from django.db.models import F
        count = queryset.count()
        # Incrementar la revisión fuerza que reaparezca para usuarios que ya lo cerraron
        queryset.update(mostrar_banner=True, banner_revision=F('banner_revision') + 1)
        self.message_user(request, f'{count} banner(s) activado(s). Los usuarios que lo habían cerrado lo verán de nuevo.')

    @admin.action(description='Desactivar banner para seleccionados')
    def desactivar_banner(self, request, queryset):
        queryset.update(mostrar_banner=False)
        self.message_user(request, f'{queryset.count()} banner(s) desactivado(s).')

@admin.register(AreaAcademica)
class AreaAcademicaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'institucion')
    search_fields = ('nombre',)
    list_filter = ('institucion',)
    
    # Mantenemos el widget filter_horizontal, que es el ideal para esta tarea.
    filter_horizontal = ('materias',)

    def get_form(self, request, obj=None, **kwargs):
        """
        Este método se llama al construir el formulario.
        Guardamos una referencia al objeto que se está editando (si existe)
        para poder usarlo en otros métodos.
        """
        # Guardamos la instancia del área actual para usarla después.
        self.instance = obj 
        return super().get_form(request, obj, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        """
        Este método personaliza el queryset para el campo 'materias',
        asegurando que solo se muestren las materias disponibles.
        """
        if db_field.name == "materias":
            # Obtenemos el área que estamos editando (si existe).
            area_actual = getattr(self, 'instance', None)
            
            # Por defecto, no mostramos ninguna materia.
            qs = Materia.objects.none()

            if area_actual:
                # CASO 1: Estamos EDITANDO un Área existente.
                # Mostramos las materias que ya pertenecen a ESTA área,
                # y las que no pertenecen a NINGUNA área (pero de la misma institución).
                qs = Materia.objects.filter(
                    Q(institucion=area_actual.institucion) & 
                    (Q(areaacademica__isnull=True) | Q(areaacademica=area_actual))
                )
            elif not request.user.is_superuser:
                # CASO 2: Estamos CREANDO un Área nueva y el usuario NO es superadmin.
                # Mostramos solo las materias de su institución que no tienen área.
                try:
                    institucion = request.user.docente.institucion
                    qs = Materia.objects.filter(institucion=institucion, areaacademica__isnull=True)
                except (AttributeError, Docente.DoesNotExist):
                    # Si el usuario no tiene institución, no mostramos nada.
                    pass
            # CASO 3: Superadmin CREANDO un área. No se muestra ninguna materia hasta que
            # el área se guarde y tenga una institución asignada. Esto es lo correcto.
            
            # Asignamos el queryset filtrado al widget.
            kwargs['queryset'] = qs.distinct()
            
        return super().formfield_for_manytomany(db_field, request, **kwargs)

@admin.register(DescriptorLogro)
class DescriptorLogroAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('descripcion_corta', 'grado', 'materia', 'periodo_academico', 'creado_por', 'institucion')
    search_fields = ('descripcion', 'materia__nombre_materia', 'creado_por__username', 'institucion__nombre')
    list_filter = ('institucion', 'grado', 'periodo_academico', 'materia')
    ordering = ('institucion', 'grado__nombre', 'materia__nombre_materia', 'periodo_academico__nombre')
    autocomplete_fields = ['grado', 'materia', 'periodo_academico', 'creado_por', 'institucion']
    list_per_page = 20

    @admin.display(description='Descripción')
    def descripcion_corta(self, obj):
        texto = str(obj.descripcion)
        return texto[:70] + '...' if len(texto) > 70 else texto

@admin.register(Aula)
class AulaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'capacidad', 'institucion')
    list_filter = ('institucion',)
    search_fields = ('nombre',)
    ordering = ('nombre',)

@admin.register(BloqueHorario)
class BloqueHorarioAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('curso', 'dia_semana', 'hora_inicio', 'hora_fin', 'aula')
    list_filter = ('dia_semana', 'curso__grado', 'curso__materia', 'aula')
    autocomplete_fields = ['curso', 'aula'] 


class OpcionInline(admin.TabularInline):
    """
    Permite editar las opciones directamente en la página de la pregunta.
    """
    model = Opcion
    extra = 1 # Muestra 1 campo de opción vacío por defecto.
    fields = ('texto', 'es_correcta')

@admin.register(Pregunta)
class PreguntaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    """
    Panel de administración para el modelo Pregunta.
    """
    list_display = ('enunciado', 'actividad', 'tipo', 'orden')
    list_filter = ('tipo', 'actividad__curso__materia', 'actividad__institucion')
    search_fields = ('enunciado', 'actividad__titulo')
    # Usamos inlines para que la creación de opciones sea intuitiva.
    inlines = [OpcionInline]
    # Hacemos que el campo 'actividad' sea un campo de búsqueda autocompletable.
    autocomplete_fields = ['actividad']  

@admin.register(IntentoActividad)
class IntentoActividadAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('estudiante', 'actividad', 'estado', 'inicio', 'fin', 'puntaje_obtenido')
    list_filter = ('estado', 'actividad__curso__materia', 'institucion')
    search_fields = ('estudiante__usuario__username', 'actividad__titulo')
    readonly_fields = ('inicio', 'fin')    

class EscalaValorativaInline(admin.TabularInline):
    model = EscalaValorativa
    extra = 1
    ordering = ('orden',)   

@admin.register(LeccionDiaria)
class LeccionDiariaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    """
    Personaliza la vista del admin para las Lecciones Diarias.
    """
    list_display = ('fecha', 'curso', 'tema_tratado', 'creado_por')
    list_filter = ('fecha', 'curso__grado', 'curso__materia', 'creado_por')
    search_fields = ('tema_tratado', 'resumen_clase', 'curso__materia__nombre_materia')
    date_hierarchy = 'fecha' # Añade una navegación por fechas muy útil
    autocomplete_fields = ['curso', 'creado_por'] # Facilita la selección

    # Hacemos que el campo de resumen sea más grande
    fieldsets = (
        (None, {
            'fields': ('curso', 'fecha', 'tema_tratado', 'resumen_clase', 'archivo_adjunto')
        }),
        ('Metadatos (Autocompletado)', {
            'classes': ('collapse',), # Opcional: para que aparezca colapsado
            'fields': ('creado_por', 'institucion'),
        }),
    )  

@admin.register(AnalisisRiesgo)
class AnalisisRiesgoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('fecha_analisis', 'periodo_academico', 'resumen')
    list_filter = ('periodo_academico',)

@admin.register(PrediccionRiesgoEstudiante)
class PrediccionRiesgoEstudianteAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('estudiante', 'materia', 'nivel_riesgo', 'analisis')
    list_filter = ('nivel_riesgo', 'materia', 'analisis__periodo_academico')
    search_fields = ('estudiante__usuario__first_name', 'estudiante__usuario__last_name')   

@admin.register(Notificacion)
class NotificacionAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('destinatario', 'mensaje', 'leido', 'fecha_creacion', 'institucion')
    list_filter = ('leido', 'fecha_creacion', 'institucion')
    search_fields = ('destinatario__username', 'destinatario__first_name', 'destinatario__last_name', 'mensaje')
    date_hierarchy = 'fecha_creacion'
    ordering = ('-fecha_creacion',)
    list_per_page = 30
    actions = ['marcar_como_leidas']

    def has_delete_permission(self, request, obj=None):
        """Solo superusuario o administrador puede eliminar notificaciones."""
        if request.user.is_superuser:
            return True
        return getattr(request.user, 'rol', '') == 'administrador'

    @admin.action(description='Marcar seleccionadas como leídas')
    def marcar_como_leidas(self, request, queryset):
        updated = queryset.update(leido=True)
        self.message_user(request, f'{updated} notificación(es) marcada(s) como leída(s).')

@admin.register(AnotacionObservador)
class AnotacionObservadorAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('fecha_hora', 'estudiante', 'tipo', 'descripcion_corta', 'registrado_por', 'sentimiento_detectado', 'requiere_revision')
    list_filter = ('requiere_revision', 'tipo', 'fecha_hora', 'estudiante__grado_actual')
    search_fields = ('estudiante__usuario__first_name', 'estudiante__usuario__last_name', 'descripcion')
    list_per_page = 20
    
    # Coloreamos la fila si requiere revisión para que sea muy visible
    def get_row_attributes(self, obj):
        if obj.requiere_revision:
            return {'class': 'bg-danger text-white'}
    
    @admin.display(description='Descripción')
    def descripcion_corta(self, obj):
        return str(obj.descripcion)[:50] + '...' if len(str(obj.descripcion)) > 50 else str(obj.descripcion)

    def has_delete_permission(self, request, obj=None):
        """
        Solo el superusuario o el administrador puede eliminar
        anotaciones del observador del estudiante.
        """
        if request.user.is_superuser:
            return True
        return getattr(request.user, 'rol', '') == 'administrador'

@admin.register(DisponibilidadDocente)
class DisponibilidadDocenteAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('docente', 'get_dia_semana_display', 'hora_inicio', 'hora_fin')
    list_filter = ('docente', 'dia_semana')

@admin.register(CitaReunion)
class CitaReunionAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('fecha_hora_inicio', 'docente', 'familiar', 'estudiante', 'estado')
    list_filter = ('estado', 'docente', 'familiar')
    search_fields = ('asunto', 'estudiante__usuario__last_name')   

@admin.register(Egresado)
class EgresadoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    institucion_lookup = 'estudiante__institucion'
    list_display = ('__str__', 'año_graduacion', 'fecha_egreso', 'estado')
    list_filter = ('año_graduacion', 'estado')
    search_fields = (
        'estudiante__usuario__first_name', 
        'estudiante__usuario__last_name',   
        'estudiante__documento_identidad'
    )
    autocomplete_fields = ('estudiante',)
    readonly_fields = ('estudiante',)


@admin.register(ArchivoHistorico)
class ArchivoHistoricoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    institucion_lookup = 'egresado__estudiante__institucion'
    list_display = ('__str__', 'año_academico', 'fecha_generacion')
    list_filter = ('año_academico', 'tipo_documento')
    search_fields = (
        'egresado__estudiante__usuario__first_name', 
        'egresado__estudiante__usuario__last_name'
    )
    autocomplete_fields = ('egresado',)  

@admin.register(SolicitudDocumento)
class SolicitudDocumentoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    institucion_lookup = 'egresado__estudiante__institucion'
    list_display = ('__str__', 'estado', 'fecha_solicitud', 'fecha_actualizacion')
    list_filter = ('estado',)
    # Sin list_editable: cambiar el estado a "Listo para Descargar" desde la
    # lista (sin pasar por el formulario de detalle, donde está archivo_generado
    # y corre la validación del modelo) permitía avisar al egresado sin
    # haber subido el archivo.
    readonly_fields = ('egresado', 'tipo_documento_solicitado', 'cuenta_por_cobrar', 'fecha_solicitud', 'fecha_actualizacion')
    autocomplete_fields = ('egresado',)
    # El campo importante a editar por el admin es 'archivo_generado'
    fields = ('egresado', 'tipo_documento_solicitado', 'estado', 'archivo_generado', 'cuenta_por_cobrar', 'fecha_solicitud', 'fecha_actualizacion')                   


@admin.register(DimensionDesarrollo)
class DimensionDesarrolloAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('nombre', 'institucion', 'orden')
    list_filter = ('institucion',)
    search_fields = ('nombre',)
    ordering = ('institucion', 'orden',)
    list_editable = ('orden',)

    # --- INICIO DE LA MODIFICACIÓN ---
    # Esta línea mágica crea un widget de dos cajas para asignar
    # las materias a la dimensión de una forma muy cómoda.
    filter_horizontal = ('materias',)
    # --- FIN DE LA MODIFICACIÓN ---

@admin.register(LogroPreescolar)
class LogroPreescolarAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('descripcion_corta', 'grado', 'dimension', 'materia', 'periodo', 'orden', 'institucion')
    list_filter = ('institucion', 'grado', 'periodo', 'dimension', 'materia')
    search_fields = ('descripcion', 'materia__nombre_materia', 'dimension__nombre')
    ordering = ('institucion', 'grado__nombre', 'dimension__orden', 'materia__nombre_materia', 'orden')
    autocomplete_fields = ['grado', 'dimension', 'materia', 'periodo', 'institucion']
    list_per_page = 20

    @admin.display(description='Descripción del Logro')
    def descripcion_corta(self, obj):
        texto = str(obj.descripcion)
        return texto[:80] + '...' if len(texto) > 80 else texto


@admin.register(EvaluacionLogroPreescolar)
class EvaluacionLogroPreescolarAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    """
    Configuración del Admin para ver las evaluaciones de logros (principalmente para depuración).
    """
    list_display = ('estudiante', 'logro', 'estado', 'registrado_por')
    list_filter = ('institucion', 'estado', 'logro__dimension')
    search_fields = ('estudiante__usuario__username', 'logro__descripcion')
    autocomplete_fields = ['estudiante', 'logro', 'estado', 'registrado_por']

# ─── Halu Sentinel Admin ──────────────────────────────────────────────────────

class InvolucradoCasoInline(admin.TabularInline):
    model = InvolucradoCaso
    extra = 1
    autocomplete_fields = ['estudiante']
    fields = ('estudiante', 'rol')


class AccionCasoInline(admin.StackedInline):
    model = AccionCaso
    extra = 0
    readonly_fields = ('fecha',)
    fields = ('tipo_accion', 'descripcion', 'ejecutado_por', 'fecha', 'evidencia')
    autocomplete_fields = ['ejecutado_por']


@admin.register(CasoConvivencia)
class CasoConvivenciaAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('radicado', 'tipo_situacion', 'estado', 'anotacion_origen',
                    'responsable', 'fecha_apertura', 'fecha_limite', 'institucion')
    list_filter = ('tipo_situacion', 'estado', 'institucion')
    search_fields = ('radicado', 'descripcion_detalle',
                     'anotacion_origen__estudiante__usuario__last_name')
    readonly_fields = ('radicado', 'fecha_apertura', 'fecha_cierre')
    date_hierarchy = 'fecha_apertura'
    inlines = [InvolucradoCasoInline, AccionCasoInline]
    autocomplete_fields = ['responsable', 'institucion']

    fieldsets = (
        ('Identificación', {
            'fields': ('radicado', 'institucion', 'tipo_situacion', 'estado')
        }),
        ('Origen y Responsable', {
            'fields': ('anotacion_origen', 'responsable', 'descripcion_detalle')
        }),
        ('Fechas', {
            'fields': ('fecha_apertura', 'fecha_limite', 'fecha_cierre')
        }),
        ('IA / Resolución', {
            'classes': ('collapse',),
            'fields': ('protocolo_ia', 'resolucion_final')
        }),
    )

    def has_delete_permission(self, request, obj=None):
        """
        Solo el superusuario o el administrador de la institución
        puede eliminar casos de convivencia (Halu Sentinel).
        """
        if request.user.is_superuser:
            return True
        return getattr(request.user, 'rol', '') == 'administrador'


@admin.register(AccionCaso)
class AccionCasoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    institucion_lookup = 'caso__institucion'
    list_display = ('caso', 'tipo_accion', 'ejecutado_por', 'fecha')
    list_filter = ('tipo_accion', 'caso__tipo_situacion', 'caso__estado')
    search_fields = ('caso__radicado', 'descripcion')
    autocomplete_fields = ['caso', 'ejecutado_por']
    readonly_fields = ('fecha',)

    def has_delete_permission(self, request, obj=None):
        """
        Solo el superusuario o el administrador puede eliminar
        acciones de casos de convivencia.
        """
        if request.user.is_superuser:
            return True
        return getattr(request.user, 'rol', '') == 'administrador'


# ─── END Halu Sentinel Admin ──────────────────────────────────────────────────


class DetalleClaseInline(admin.TabularInline):
    """
    Permite ver y editar los detalles de cada clase directamente
    dentro de la página de la planeación principal.
    """
    model = DetalleClase
    extra = 0 # No mostrar formularios extra por defecto
    readonly_fields = ('numero_clase', 'tema_clase', 'actividades_inicio', 'actividades_desarrollo', 'actividades_cierre')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


class DetalleClaseInline(admin.TabularInline):
    model = DetalleClase
    extra = 0
    readonly_fields = ('numero_clase', 'tema_clase', 'actividades_inicio', 'actividades_desarrollo', 'actividades_cierre')
    can_delete = False
    def has_add_permission(self, request, obj=None):
        return False

@admin.register(PlaneacionClase)
class PlaneacionClaseAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'titulo', 'curso', 'docente', 'estado_generacion', 'ultima_actualizacion')
    list_filter = ('estado_generacion', 'institucion', 'metodologia')
    search_fields = ('titulo', 'docente__usuario__first_name', 'docente__usuario__last_name', 'curso__materia__nombre_materia')
    
    # --- INICIO DE LA CORRECCIÓN CLAVE ---
    # Hacemos que el campo 'estado_generacion' sea editable.
    readonly_fields = ('fecha_creacion', 'ultima_actualizacion', 'error_generacion')
    
    fieldsets = (
        ('Información Principal', {
            'fields': ('titulo', 'curso', 'docente', 'metodologia', 'duracion_clases')
        }),
        ('Estado de la Generación', {
            # Ahora puedes cambiar el estado manualmente desde aquí
            'fields': ('estado_generacion', 'error_generacion', 'fecha_creacion', 'ultima_actualizacion')
        }),
        ('Contenido Generado por IA', {
            'classes': ('collapse',),
            'fields': ('objetivos_aprendizaje', 'recursos_necesarios', 'criterios_evaluacion'),
        }),
    )
    # --- FIN DE LA CORRECCIÓN CLAVE ---

    inlines = [DetalleClaseInline]


# ══════════════════════════════════════════════════════════════════════════════
#  CORTE PREVENTIVO
# ══════════════════════════════════════════════════════════════════════════════

@admin.register(ConfiguracionCortePreventivo)
class ConfiguracionCortePreventivoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('institucion', 'umbral_riesgo_bajo', 'umbral_riesgo_medio',
                    'porcentaje_inasistencia_alerta', 'permitir_descarga_familiar')
    list_filter  = ('institucion',)
    fieldsets = (
        ('Institución', {'fields': ('institucion',)}),
        ('Umbrales de Riesgo', {
            'description': 'Promedio mínimo para cada nivel. Se recomienda Bajo=2.9, Medio=3.4.',
            'fields': ('umbral_riesgo_bajo', 'umbral_riesgo_medio', 'porcentaje_inasistencia_alerta'),
        }),
        ('Contenido del Informe', {
            'fields': (
                'mostrar_promedio_parcial', 'mostrar_asistencia',
                'mostrar_observaciones_docente', 'firma_rector_en_reporte',
                'permitir_descarga_familiar',
            ),
        }),
        ('Pie de Página PDF', {'fields': ('texto_pie_pagina',)}),
    )


class ResultadoCorteInline(admin.TabularInline):
    model   = ResultadoCorteEstudiante
    extra   = 0
    fields  = ('estudiante', 'promedio_general', 'nivel_riesgo',
               'porcentaje_asistencia', 'materias_en_riesgo_count',
               'requiere_citacion_padres', 'notificacion_enviada')
    readonly_fields = ('estudiante', 'promedio_general', 'nivel_riesgo',
                       'porcentaje_asistencia', 'materias_en_riesgo_count',
                       'notificacion_enviada')
    show_change_link = True
    can_delete       = False
    def has_add_permission(self, request, obj=None):
        return False


@admin.register(CortePreventivo)
class CortePreventivoAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display  = ('nombre_corte', 'institucion', 'grado', 'periodo_academico',
                     'fecha_corte', 'estado', 'total_estudiantes_evaluados',
                     'total_en_riesgo', 'generado_por')
    list_filter   = ('institucion', 'estado', 'grado', 'periodo_academico')
    search_fields = ('nombre_corte', 'grado__nombre', 'periodo_academico__nombre')
    ordering      = ('-fecha_corte', 'grado__nombre')
    readonly_fields = ('fecha_generacion', 'fecha_publicacion',
                       'total_estudiantes_evaluados', 'total_en_riesgo', 'generado_por')
    fieldsets = (
        ('Identificación', {
            'fields': ('institucion', 'nombre_corte', 'grado', 'periodo_academico', 'fecha_corte'),
        }),
        ('Estado y Estadísticas', {
            'fields': ('estado', 'total_estudiantes_evaluados', 'total_en_riesgo',
                       'fecha_generacion', 'fecha_publicacion', 'generado_por'),
        }),
        ('Observaciones', {
            'fields': ('observacion_general',),
        }),
    )
    inlines = [ResultadoCorteInline]


class DetalleMateriaInline(admin.TabularInline):
    model   = DetalleMateriaCortePrev
    extra   = 0
    fields  = ('curso', 'promedio_materia', 'nivel_desempeno', 'en_riesgo',
               'actividades_registradas', 'actividades_calificadas', 'actividades_pendientes')
    readonly_fields = fields
    can_delete      = False
    def has_add_permission(self, request, obj=None):
        return False


@admin.register(ResultadoCorteEstudiante)
class ResultadoCorteEstudianteAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display  = ('estudiante', 'corte', 'promedio_general', 'nivel_riesgo',
                     'porcentaje_asistencia', 'materias_en_riesgo_count',
                     'requiere_citacion_padres', 'notificacion_enviada')
    list_filter   = ('nivel_riesgo', 'requiere_citacion_padres',
                     'notificacion_enviada', 'corte__institucion')
    search_fields = ('estudiante__usuario__first_name', 'estudiante__usuario__last_name',
                     'corte__nombre_corte')
    readonly_fields = ('promedio_general', 'nivel_desempeno_general', 'nivel_riesgo',
                       'porcentaje_asistencia', 'total_actividades_registradas',
                       'total_actividades_calificadas', 'materias_en_riesgo_count',
                       'notificacion_enviada', 'fecha_notificacion')
    inlines = [DetalleMateriaInline]


@admin.register(DetalleMateriaCortePrev)
class DetalleMateriaCortePrevAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display  = ('resultado_estudiante', 'curso', 'promedio_materia',
                     'nivel_desempeno', 'en_riesgo', 'actividades_registradas',
                     'actividades_calificadas', 'actividades_pendientes')
    list_filter   = ('en_riesgo', 'nivel_desempeno', 'institucion')
    search_fields = ('curso__materia__nombre_materia',
                     'resultado_estudiante__estudiante__usuario__last_name')
    readonly_fields = ('promedio_materia', 'nivel_desempeno', 'en_riesgo',
                       'actividades_registradas', 'actividades_calificadas',
                       'actividades_pendientes')     

@admin.register(DBAPredefinido)
class DBAPredefinidoAdmin(admin.ModelAdmin):
    list_display  = ('numero', 'area', 'grado', 'enunciado_corto', 'version_men')
    list_filter   = ('area', 'grado', 'version_men')
    search_fields = ('enunciado', 'evidencias')
    ordering      = ('area', 'grado', 'numero')

    def enunciado_corto(self, obj):
        return obj.enunciado[:80] + '…' if len(obj.enunciado) > 80 else obj.enunciado
    enunciado_corto.short_description = 'Enunciado'


@admin.register(EventoInstitucional)
class EventoInstitucionalAdmin(InstitucionScopedAdminMixin, admin.ModelAdmin):
    list_display = ('titulo', 'fecha', 'categoria', 'recurrente_anual', 'activo', 'institucion')
    list_filter = ('institucion', 'categoria', 'recurrente_anual', 'activo')
    search_fields = ('titulo', 'descripcion')
    readonly_fields = ('ultima_alerta_fecha', 'creado_por', 'creado_en')
