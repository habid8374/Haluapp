# finanzas/models.py
from django.db import models
from gestion_academica.models import NivelEscolaridad
from django.core.exceptions import ValidationError
from django.conf import settings
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from django.db.models import Sum
from django.utils import timezone
import datetime
from datetime import date
import calendar
from decimal import Decimal
from .managers import CuentaPorCobrarEstudianteManager
from django.db import transaction
from django.views.generic import ListView
from django.contrib.auth.mixins import LoginRequiredMixin
from datetime import timedelta
from django.apps import apps
from utils.encrypted_fields import EncryptedCharField




# Lista de nombres de meses en español (como constante global, fuera de cualquier función)
NOMBRES_MESES_ESPANOL = {
    1: 'Enero', 2: 'Febrero', 3: 'Marzo', 4: 'Abril', 5: 'Mayo', 6: 'Junio',
    7: 'Julio', 8: 'Agosto', 9: 'Septiembre', 10: 'Octubre', 11: 'Noviembre', 12: 'Diciembre'
}

ESTADOS_CUENTA = [
    ('PENDIENTE', 'Pendiente'),
    ('PAGADO_PARCIAL', 'Pagado Parcialmente'),
    ('PAGADO', 'Pagado Completamente'),
    ('VENCIDO', 'Vencido'),
    ('ANULADO', 'Anulado'),
]

def _default_bloqueo_secciones():
    """Preset del bloqueo manual de estudiante: qué secciones se ocultan por
    defecto. Se puede ajustar por institución desde la pantalla de bloqueos."""
    return ['notas', 'progreso', 'boletin']


class ModuloPlataforma(models.Model):
    """Catálogo de módulos que ofrece la plataforma (Admisiones, Simulacros,
    PIAR, etc.). Cada institución «contrata» los que incluye su plan mediante el
    M2M `InstitucionEducativa.modulos_contratados`.

    Es un catálogo GLOBAL de plataforma (sin institución): solo lo administra el
    propietario/superusuario. Agregar un módulo nuevo es crear una fila aquí —
    no requiere migración. Si la fila tiene `prefijo_url`, el acceso por URL a
    ese módulo se bloquea automáticamente para las instituciones que no lo
    tengan contratado (vía middleware)."""
    codigo = models.SlugField(
        max_length=40, unique=True,
        verbose_name="Código",
        help_text="Identificador interno del módulo, ej. 'admisiones' (sin espacios).",
    )
    nombre = models.CharField(max_length=80, verbose_name="Nombre visible")
    descripcion = models.CharField(max_length=255, blank=True, verbose_name="Descripción")
    icono = models.CharField(
        max_length=40, blank=True, verbose_name="Ícono",
        help_text="Clase de Bootstrap Icons, ej. 'bi-mortarboard'.",
    )
    prefijo_url = models.CharField(
        max_length=255, blank=True, verbose_name="Prefijo de URL",
        help_text=(
            "Prefijo(s) de URL del módulo, ej. '/admisiones/'. Puedes poner "
            "VARIOS separados por espacio si el módulo abarca varias rutas "
            "(ej. los juegos). Si se define, el acceso a esas rutas se bloquea "
            "para las instituciones que no tengan el módulo contratado. Déjalo "
            "vacío si el módulo no se bloquea por URL."
        ),
    )
    orden = models.PositiveSmallIntegerField(default=100, verbose_name="Orden")
    activo = models.BooleanField(
        default=True, verbose_name="Activo",
        help_text="Si se desactiva, el módulo deja de ofrecerse a TODAS las instituciones.",
    )

    class Meta:
        verbose_name = "Módulo de la plataforma"
        verbose_name_plural = "Módulos de la plataforma"
        ordering = ['orden', 'nombre']

    def __str__(self):
        return self.nombre

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from finanzas.modulos import limpiar_cache_prefijos
        limpiar_cache_prefijos()

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        from finanzas.modulos import limpiar_cache_prefijos
        limpiar_cache_prefijos()
        return result


class PuntoConsumoIA(models.Model):
    """Catálogo de «puntos» del código donde la plataforma puede consumir la IA
    (Gemini/Claude) de una institución: Halu Sentinel, el planificador de clases,
    el resumen de boletín, etc. Cada institución elige cuáles tiene habilitados
    mediante el M2M `InstitucionEducativa.puntos_ia_habilitados`.

    Es un catálogo GLOBAL de plataforma (sin institución): solo lo administra el
    propietario/superusuario. Agregar un punto nuevo es crear una fila aquí — no
    requiere migración. Si una institución no tiene NINGUNA fila marcada (nunca
    configuró el checklist), se asume que la IA puede usarse en todos los puntos
    (compatibilidad con instituciones que ya la usaban antes de este control)."""
    codigo = models.SlugField(
        max_length=60, unique=True,
        verbose_name="Código",
        help_text="Identificador interno del punto, ej. 'halu_sentinel_convivencia' (sin espacios).",
    )
    nombre = models.CharField(max_length=120, verbose_name="Nombre visible")
    descripcion = models.CharField(max_length=255, blank=True, verbose_name="Descripción")
    orden = models.PositiveSmallIntegerField(default=100, verbose_name="Orden")

    class Meta:
        verbose_name = "Punto de consumo de IA"
        verbose_name_plural = "Puntos de consumo de IA"
        ordering = ['orden', 'nombre']

    def __str__(self):
        return self.nombre


class InstitucionEducativa(models.Model):

    nombre = models.CharField(max_length=100, verbose_name="Nombre de la Institución Educativa")
    nit = models.CharField(max_length=20, unique=True, verbose_name="NIT")
    direccion = models.CharField(max_length=255, blank=True, null=True, verbose_name="Dirección")
    telefono = models.CharField(max_length=20, blank=True, null=True, verbose_name="Teléfono")
    correo_electronico = models.EmailField(blank=True, null=True, verbose_name="Correo Electrónico de Contacto")
    logo = models.ImageField(upload_to='logos/', blank=True, null=True, verbose_name="Logo")
    texto_aprobacion = models.CharField(max_length=255, blank=True, default="Aprobado por Secretaria de Educación Departamental", verbose_name="Texto de Aprobación")
    texto_resolucion = models.TextField(blank=True, default="Resolución Ampliación Nivel Básica Primaria\nN°3161 del 18 de octubre de 2022", verbose_name="Texto de Resolución(es)")
    codigo_dane = models.CharField(max_length=50, blank=True, verbose_name="Código de Identificación DANE")
    ciudad_departamento = models.CharField(max_length=150, blank=True, default="Sabanalarga - Atlántico", verbose_name="Ciudad y Departamento")
    # --- Configuración SIMAT (reporte de matrícula al MEN) ---
    simat_municipio_etc = models.ForeignKey(
        'simat.Municipio', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name="SIMAT · Municipio (ETC)",
        help_text="Municipio/distrito de la Secretaría de Educación (ETC). "
                  "Se elige de la lista oficial DIVIPOLA; el código DANE se toma de ahí.",
    )
    simat_calendario = models.CharField(
        max_length=1, blank=True, choices=[('A', 'Calendario A'), ('B', 'Calendario B')],
        verbose_name="SIMAT · Calendario",
    )
    simat_sector = models.CharField(
        max_length=12, blank=True,
        choices=[('OFICIAL', 'Oficial'), ('NO_OFICIAL', 'No oficial')],
        verbose_name="SIMAT · Sector",
    )
    simat_prestacion_servicio = models.CharField(
        max_length=2, blank=True, verbose_name="SIMAT · Prestación del servicio",
        help_text="Código de prestación del servicio que asigna el MEN al establecimiento "
                  "(según la Secretaría de Educación). Se usa en el reporte plano.",
    )
    simat_consecutivo_sede_automatico = models.BooleanField(
        default=True, verbose_name="SIMAT · Numerar consecutivo de sedes automáticamente",
        help_text="Si está activo, al crear una sede el sistema le asigna el consecutivo "
                  "(Principal=01, anexas 02, 03…) y queda editable. Si se desactiva, el "
                  "consecutivo se digita manualmente en cada sede.",
    )
    nombre_rectora = models.CharField(max_length=150, blank=True, verbose_name="Nombre Completo del Rector(a)")
    firma_rectora = models.ImageField(upload_to='firmas/', blank=True, null=True, verbose_name="Firma del Rector(a) (Imagen)")
    eslogan = models.CharField(max_length=255, blank=True, null=True, verbose_name="Eslogan (Opcional)")
    cuenta_bancaria = models.CharField(max_length=255, blank=True, null=True, verbose_name="Información Cuenta Bancaria", help_text="Ej: Ahorros Bancolombia 123-456789-00")
    pagos_digitales = models.CharField(max_length=255, blank=True, null=True, verbose_name="Información Nequi/Daviplata", help_text="Ej: Nequi 300-123-4567")
    codigo_convenio_bancario = models.CharField(
        max_length=13, blank=True, null=True,
        verbose_name="Código de Convenio Bancario (Recaudo Referenciado)",
        help_text="Los 13 dígitos que tu banco (Bancolombia u otro con recaudo referenciado GS1) "
                   "te asigna al abrir ese servicio. Sin esto, los recibos con código de barras "
                   "para pagar en el banco no se generan — la facturación masiva sigue funcionando igual.",
    )
    TIPO_INSTITUCION_CHOICES = [
        ('privado', 'Privado'),
        ('publico', 'Público'),
    ]
    tipo_institucion = models.CharField(
        max_length=10,
        choices=TIPO_INSTITUCION_CHOICES,
        default='privado',
        verbose_name="Tipo de Institución",
        help_text="Privado: cobra mensualidades. Público: financiado por el Estado, sin cobros a estudiantes.",
    )
    usa_modulo_financiero = models.BooleanField(
        default=True,
        verbose_name="Usa el módulo financiero",
        help_text=(
            "Si se desactiva, esta institución NO ve el módulo de finanzas y la "
            "matrícula NO genera cuentas de cobro (los pagos se manejan por fuera "
            "de la plataforma). Independiente de si es pública o privada."
        ),
    )
    modulos_contratados = models.ManyToManyField(
        'ModuloPlataforma',
        blank=True,
        related_name='instituciones',
        verbose_name="Módulos contratados (plan)",
        help_text=(
            "Marca los módulos que este colegio compró en su plan. Los módulos "
            "que NO estén marcados se ocultan del menú y se bloquean para los "
            "usuarios de esta institución (el superusuario siempre los ve)."
        ),
    )
    puntos_ia_habilitados = models.ManyToManyField(
        'PuntoConsumoIA',
        blank=True,
        related_name='instituciones',
        verbose_name="Dónde se puede usar la IA",
        help_text=(
            "Marca los puntos de la plataforma donde la IA (Gemini/Claude) puede "
            "consumir la API key de esta institución, ej. solo en Halu Sentinel. "
            "Si no marcas ninguno, la IA queda disponible en todos los puntos "
            "(comportamiento por defecto)."
        ),
    )
    IDIOMA_CHOICES = [
        ('en', 'Inglés'),
        ('fr', 'Francés'),
        ('pt', 'Portugués'),
        ('de', 'Alemán'),
        ('zh', 'Mandarín'),
    ]
    # Idiomas de INTERFAZ con catálogo de traducción (.po/.mo) realmente
    # disponible hoy. El español es la base y siempre está. Cuando se traduzca
    # otro idioma (pt/de/zh), se agrega aquí.
    IDIOMAS_INTERFAZ_DISPONIBLES = ('en', 'fr', 'de')
    es_bilingue = models.BooleanField(
        default=False,
        verbose_name="Institución Bilingüe / Multiidioma",
        help_text="Activa campos de segundo idioma en materias y mallas curriculares.",
    )
    idioma_secundario = models.CharField(
        max_length=5,
        choices=IDIOMA_CHOICES,
        blank=True,
        default='en',
        verbose_name="Idioma Secundario de Instrucción",
        help_text="Idioma en que se dictan las materias bilingües (por defecto inglés).",
    )
    idiomas_contratados = models.JSONField(
        default=list, blank=True,
        verbose_name="Idiomas de interfaz contratados",
        help_text="Idiomas (además del español, que siempre está) en los que este "
                  "colegio puede ver la plataforma. Se muestran en el selector de "
                  "idioma de cada usuario.",
    )
    nota_minima_aprobacion = models.DecimalField(max_digits=3, decimal_places=2, default=Decimal('3.0'), verbose_name="Nota Mínima para Aprobar", help_text="La nota que un estudiante debe alcanzar o superar para aprobar (ej: 3.0, 3.5).")
    escala_valorativa_texto = models.CharField(max_length=255, blank=True, default="Sup = Superior, Alt = Alto, Bas = Básico, Baj = Bajo", verbose_name="Texto de la Escala Valorativa")
    google_calendar_embed_code = models.TextField(blank=True, null=True, verbose_name="Código para insertar Google Calendar")
    mp_public_key_test = models.CharField(max_length=255, blank=True, null=True, verbose_name="Public Key de Prueba (Mercado Pago)")
    mp_access_token_test = EncryptedCharField(blank=True, null=True, verbose_name="Access Token de Prueba (Mercado Pago)")
    mp_public_key_prod = models.CharField(max_length=255, blank=True, null=True, verbose_name="Public Key de Producción (Mercado Pago)")
    mp_access_token_prod = EncryptedCharField(blank=True, null=True, verbose_name="Access Token de Producción (Mercado Pago)")
    mp_modo_produccion = models.BooleanField(default=False, verbose_name="¿Activar modo producción para Mercado Pago?", help_text="Si está desmarcado, se usarán las credenciales de prueba.")
    mp_webhook_secret = EncryptedCharField(
        blank=False,
        default="",
        verbose_name="Secret de firma Webhooks (Mercado Pago)",
        help_text="Secret generado en Mercado Pago > Tu integración > Webhooks (obligatorio para validar notificaciones).",
    )
    google_api_key = EncryptedCharField(
        blank=False,
        default="",
        verbose_name="Google API Key (Gemini)",
        help_text="Clave de la API de Google AI / Gemini para esta institución (obligatoria para funciones de IA).",
    )
    claude_api_key = EncryptedCharField(
        blank=True,
        null=True,
        verbose_name="Claude API Key (Anthropic)",
        help_text="Clave de la API de Claude (Anthropic) para esta institución. Opcional: se usa como respaldo automático si Gemini falla.",
    )
    # ---- Tope de consumo de IA (protección de costos) ----
    ia_tope_mensual_cop = models.DecimalField(
        max_digits=12, decimal_places=0, default=0,
        verbose_name="Tope de IA mensual (COP)",
        help_text="Costo estimado máximo de IA por mes para esta institución. 0 = sin tope.",
    )
    ia_bloquear_al_superar = models.BooleanField(
        default=True,
        verbose_name="Bloquear IA al superar el tope",
        help_text="Si está activo, al alcanzar el tope se pausan las funciones de IA (aviso amable). Si no, solo se registra el consumo.",
    )
    # ---- Brevo API (prioridad sobre SMTP) ----
    brevo_api_key = EncryptedCharField(
        blank=True,
        null=True,
        verbose_name="Brevo API Key",
        help_text="Clave API de Brevo para correos transaccionales. Tiene prioridad sobre SMTP si está configurada.",
    )
    brevo_sender_email = models.EmailField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name="Email Remitente Brevo",
        help_text="Email verificado en Brevo desde el que se envían los correos. Ej: notificaciones@micolegio.com",
    )
    brevo_sender_name = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name="Nombre Remitente Brevo",
        help_text="Nombre que aparece como remitente. Ej: 'Colegio San José'. Si no se configura, se usa el nombre de la institución.",
    )
    # ---- SMTP (fallback si Brevo no está configurado) ----
    email_host_user = models.EmailField(max_length=255, blank=True, null=True, verbose_name="Correo para Envío de Notificaciones (SMTP User)", help_text="Ej: notificaciones@micolegio.com")
    email_host_password = EncryptedCharField(blank=True, null=True, verbose_name="Contraseña de Aplicación (SMTP Password)", help_text="¡IMPORTANTE! Usa una contraseña de aplicación generada, no tu contraseña principal.")
    email_host = models.CharField(max_length=255, blank=True, null=True, verbose_name="Servidor SMTP", default="smtp.gmail.com")
    email_port = models.PositiveIntegerField(blank=True, null=True, verbose_name="Puerto SMTP", default=587)
    email_use_tls = models.BooleanField(default=True, verbose_name="¿Usar TLS?")
    activa = models.BooleanField(
        default=True,
        verbose_name="Institución Activa",
        help_text="Desmarca esta casilla para bloquear el acceso de todos los usuarios de esta institución (excepto super-admins)."
    )

    # ---- Política de bloqueo del portal del estudiante por mora (Fase C) ----
    bloquear_portal_por_mora = models.BooleanField(
        default=True,
        verbose_name="¿Bloquear portal del estudiante si tiene mensualidades vencidas?",
        help_text=(
            "Si está activo, los estudiantes con cuentas vencidas no podrán "
            "acceder a deberes, actividades, calificaciones, lecciones, ni "
            "boletín. Solo verán su estado de cartera con CTA para pagar."
        ),
    )
    dias_gracia_mora = models.PositiveIntegerField(
        default=0,
        verbose_name="Días de gracia para mora",
        help_text=(
            "Días de margen tras el vencimiento antes de bloquear el portal. "
            "Ej: 3 → no se bloquea hasta 3 días después del vencimiento. "
            "Solo aplica si 'bloquear_portal_por_mora' está activo."
        ),
    )
    # ---- Bloqueo MANUAL del estudiante (por Secretaría): qué se le oculta ----
    bloqueo_secciones = models.JSONField(
        default=_default_bloqueo_secciones,
        blank=True,
        verbose_name="Secciones que se ocultan al estudiante bloqueado manualmente",
        help_text=(
            "Lista de secciones del portal que NO podrá ver un estudiante con el "
            "acceso bloqueado manualmente (ej. por no pago). El resto del portal "
            "sigue disponible. Se configura con casillas en la pantalla de "
            "Bloqueos de Estudiantes."
        ),
    )
    tarifa_mensual_plataforma = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        verbose_name="Tarifa Mensual de la Plataforma ($)",
        help_text="El valor que esta institución paga mensualmente por usar HALU."
    )
    comision_por_transaccion_porcentaje = models.DecimalField(
        max_digits=5, decimal_places=2, default=0,
        verbose_name="Comisión por Transacción (%)",
        help_text="Porcentaje de comisión a cobrar sobre cada pago procesado por la pasarela. Ej: 1.5 para 1.5%"
    )
    def __str__(self):
        return self.nombre

    def es_multisede(self):
        """Disparador de features por sede: True si la institución tiene 2+ sedes
        ACTIVAS. La UI usa esto para 'revelación progresiva': un colegio de una
        sola sede NO ve controles de sede (usa la Principal por defecto); uno con
        varias sedes SÍ ve los filtros/selectores de sede. Así el sistema se
        adapta solo, sin ruido para la mayoría."""
        try:
            return self.sedes.filter(activa=True).count() > 1
        except Exception:
            return False

    def idiomas_interfaz(self):
        """[(codigo, etiqueta_nativa)] de los idiomas de interfaz de este colegio:
        SIEMPRE Español + los idiomas contratados que tengan traducción disponible.
        Compatibilidad: si aún no hay contratados pero el colegio es bilingüe con un
        idioma_secundario traducible, se usa ese (comportamiento anterior)."""
        from django.conf import settings
        etiquetas = dict(settings.LANGUAGES)
        codigos = ['es']
        for c in (self.idiomas_contratados or []):
            if c in self.IDIOMAS_INTERFAZ_DISPONIBLES and c not in codigos:
                codigos.append(c)
        if len(codigos) == 1 and self.es_bilingue and self.idioma_secundario in self.IDIOMAS_INTERFAZ_DISPONIBLES:
            codigos.append(self.idioma_secundario)
        return [(c, etiquetas.get(c, c)) for c in codigos]

    def codigos_idioma_interfaz(self):
        """Solo los códigos de idioma de interfaz habilitados para este colegio
        (para validar el cambio de idioma de un usuario)."""
        return [c for c, _lbl in self.idiomas_interfaz()]

    @property
    def tiene_multiidioma(self):
        """True si el colegio ofrece al menos un idioma además del español."""
        return len(self.idiomas_interfaz()) > 1

    def clean(self):
        super().clean()
        errs = {}
        if not (self.google_api_key or "").strip():
            errs["google_api_key"] = "La API key de Google AI / Gemini es obligatoria para esta institución."
        if not (self.mp_webhook_secret or "").strip():
            errs["mp_webhook_secret"] = "El secret de firma de webhooks de Mercado Pago es obligatorio."
        if errs:
            raise ValidationError(errs)

    class Meta:
        verbose_name = "Institución Educativa"
        verbose_name_plural = "Instituciones Educativas"
        permissions = [
            ("can_manage_institutions", "Puede gestionar instituciones educativas"),
            (
                "acceso_modulo_finanzas",
                "Puede acceder al módulo de finanzas (panel, reportes y exportaciones)",
            ),
        ]
        constraints = [
            # Único CUANDO está configurado (varias instituciones pueden dejarlo
            # vacío mientras no tengan convenio bancario). Evita que dos colegios
            # queden con el mismo código y sus recibos de recaudo bancario
            # (código de barras) terminen generando referencias que el banco
            # no pueda distinguir entre uno y otro — el dinero se aplicaría a
            # la institución equivocada.
            models.UniqueConstraint(
                fields=["codigo_convenio_bancario"],
                condition=~models.Q(codigo_convenio_bancario="") & models.Q(codigo_convenio_bancario__isnull=False),
                name="institucion_codigo_convenio_bancario_unico",
            ),
        ]

class CuentaContable(models.Model):
    class TipoCuenta(models.TextChoices):
        INGRESO = 'INGRESO', 'Ingreso'
        GASTO = 'GASTO', 'Gasto'
        ACTIVO = 'ACTIVO', 'Activo'
        PASIVO = 'PASIVO', 'Pasivo'
        PATRIMONIO = 'PATRIMONIO', 'Patrimonio'

    codigo = models.CharField(max_length=20, verbose_name="Código PUC")
    nombre = models.CharField(max_length=200, verbose_name="Nombre de la Cuenta")
    tipo = models.CharField(max_length=20, choices=TipoCuenta.choices, verbose_name="Tipo de Cuenta")
    institucion = models.ForeignKey(
        'InstitucionEducativa', 
        on_delete=models.CASCADE,
        verbose_name="Institución"
    )

    def __str__(self):
        return f"{self.codigo} - {self.nombre}"

    class Meta:
        verbose_name = "Cuenta Contable (PUC)"
        verbose_name_plural = "Cuentas Contables (PUC)"
        unique_together = ('codigo', 'institucion')
        ordering = ['codigo']         



# --- MODELOS PARA GESTIÓN DE PAGOS ---

class TipoConceptoPago(models.Model):
    nombre = models.CharField(max_length=100, verbose_name="Nombre del Tipo de Concepto")
    descripcion = models.TextField(blank=True, null=True, verbose_name="Descripción Adicional")    
    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE, verbose_name="Institución")

    def __str__(self):
        return f"{self.nombre} ({self.institucion.nombre})"

    class Meta:
        verbose_name = "Tipo de Concepto de Pago"
        verbose_name_plural = "Tipos de Conceptos de Pago"
        ordering = ['nombre']
        # CAMBIO 2: La unicidad ahora es por nombre + institución
        unique_together = ('nombre', 'institucion')


class ConceptoPago(models.Model):
    tipo_concepto = models.ForeignKey(TipoConceptoPago, on_delete=models.PROTECT, verbose_name="Tipo de Concepto")
    nombre_concepto = models.CharField(max_length=200, verbose_name="Nombre Específico del Concepto")
    descripcion_detallada = models.TextField(blank=True, null=True, verbose_name="Descripción Detallada")
    valor = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Valor Estándar del Concepto")
    periodo_academico_aplicable = models.ForeignKey(
        'gestion_academica.PeriodoAcademico',
        on_delete=models.SET_NULL, null=True, blank=True,
        related_name='conceptos_pago', verbose_name="Periodo Académico Aplicable (Opcional)"
    )
    fecha_vencimiento_general = models.DateField(null=True, blank=True, verbose_name="Fecha de Vencimiento General (Opcional)")
    automatico = models.BooleanField(default=False, verbose_name="¿Generar automáticamente al registrar estudiante?")
    
    es_pago_inscripcion = models.BooleanField(
        default=False, 
        verbose_name="¿Es el concepto de pago de Inscripción?",
        help_text="Marcar solo para el único concepto que se usará para cobrar la inscripción/postulación."
    )

    permite_mora = models.BooleanField(
        default=False, 
        verbose_name="¿Permite generar mora?",
        help_text="Marcar si este concepto debe generar intereses si se vence."
    )
    porcentaje_mora_mensual = models.DecimalField(
        max_digits=5, decimal_places=2,
        null=True, blank=True,
        verbose_name="Porcentaje de Mora Mensual (%)",
        help_text="Ej: 2.5 para 2.5%. Solo aplica si se marca 'Permite generar mora'."
    )

    cuenta_contable = models.ForeignKey(
        CuentaContable, 
        on_delete=models.SET_NULL, 
        null=True, blank=True,
        limit_choices_to={'tipo': 'INGRESO'}, # Solo permite seleccionar cuentas de tipo Ingreso
        verbose_name="Cuenta Contable (PUC)"
    )
    
    
    es_pago_matricula = models.BooleanField(
        default=False,
        verbose_name="¿Es el concepto de pago de Matrícula?",
        help_text="Marcar solo para el único concepto que se usará para cobrar la matrícula oficial."
    )

    es_pago_pension = models.BooleanField(
        default=False,
        verbose_name="¿Es un concepto de pago de Pensión / Mensualidad?",
        help_text=(
            "Marca todas las mensualidades del año lectivo (Feb–Nov). "
            "Las cuentas por cobrar mensuales se crean automáticamente "
            "tomando los conceptos con este flag y filtrados por Nivel."
        ),
    )

    es_solicitable_por_egresado = models.BooleanField(
        default=False,
        verbose_name="¿Es solicitable desde el Portal de Egresados?",
        help_text="Marcar si este concepto debe aparecer en la lista de documentos que un egresado puede solicitar y pagar."
    )
    nivel_escolaridad = models.ForeignKey(
        NivelEscolaridad,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        verbose_name="Nivel de Escolaridad (si aplica)",
        help_text="Asigna esto si el valor es solo para un nivel (ej: Matrícula Primaria)."
    )
    

    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE, verbose_name="Institución")

    def clean(self):
        # Validación para asegurar que el porcentaje se ingrese si se permite mora
        if self.permite_mora and not self.porcentaje_mora_mensual:
            raise ValidationError({'porcentaje_mora_mensual': 'Debe especificar un porcentaje si el concepto permite mora.'})


    class Meta:
        permissions = []
        verbose_name = "Concepto de Pago"
        verbose_name_plural = "Conceptos de Pago"
        ordering = ['periodo_academico_aplicable', 'nombre_concepto']
        unique_together = ('nombre_concepto', 'tipo_concepto', 'institucion',)

    def __str__(self):
        return f"{self.nombre_concepto} (${self.valor:.2f})"
    
ESTADOS_CUENTA = [
        ('PENDIENTE', 'Pendiente'),
        ('PAGADO_PARCIAL', 'Pagado Parcialmente'),
        ('PAGADO', 'Pagado Completamente'),
        ('VENCIDO', 'Vencido'),
        ('ANULADO', 'Anulado'),
        ('CASTIGADA', 'Castigada (Incobrable)'),
    ]

def default_fecha_vencimiento():
    return timezone.now().date() + timedelta(days=15)    


class CuentaPorCobrarEstudiante(models.Model):
    estudiante = models.ForeignKey(
        'gestion_academica.Estudiante',
        on_delete=models.PROTECT,
        related_name='cuentas_por_cobrar', # Apodo único
        null=True, blank=True
    )
    concepto_pago = models.ForeignKey(ConceptoPago, on_delete=models.PROTECT, related_name='instancias_cobro', verbose_name="Concepto de Pago")
    monto_asignado = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Monto Asignado al Estudiante", default=Decimal('0.00'))
    fecha_vencimiento_especifica = models.DateField(verbose_name="Fecha de Vencimiento para este Estudiante")
    estado = models.CharField(max_length=20, choices=ESTADOS_CUENTA, default='PENDIENTE', verbose_name="Estado de la Cuenta")
    fecha_creacion = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de Creación de la Cuenta")
    ultima_modificacion = models.DateTimeField(auto_now=True, verbose_name="Última Modificación")
    observaciones_internas = models.TextField(blank=True, null=True, verbose_name="Observaciones Internas (Admin)")
    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE, editable=False)
    mercadopago_preference_id = models.CharField(max_length=255, blank=True, null=True, verbose_name="ID de Preferencia (Mercado Pago)")
    referencia_pago_externo = models.CharField(max_length=255, blank=True, null=True, verbose_name="Referencia de Pago Externo")
    numero_documento = models.PositiveIntegerField(null=True, blank=True, editable=False, verbose_name="Número de Factura")
    año = models.PositiveIntegerField(null=True, blank=True, verbose_name="Año del Cobro")
    mes = models.PositiveIntegerField(null=True, blank=True, verbose_name="Mes del Cobro (2-11)")
    motivo_castigo = models.TextField(blank=True, null=True, verbose_name="Motivo de castigo (incobrable)")
    fecha_castigo = models.DateField(null=True, blank=True, verbose_name="Fecha de castigo")
    ultimo_recordatorio_pago_enviado = models.DateField(
        null=True, blank=True, editable=False,
        verbose_name="Fecha del último recordatorio de pago enviado",
        help_text="Evita mandar el recordatorio dos veces el mismo día si el "
                   "envío automático y el botón manual coinciden.",
    )
    aspirante = models.ForeignKey(
        'admisiones.Aspirante',
        on_delete=models.CASCADE,
        related_name='cuentas_por_cobrar_aspirante', # Apodo único
        null=True, blank=True
    )
    cuenta_origen_mora = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name='cargos_mora_generados',
        verbose_name="Cuenta sobre la que se generó esta mora",
        help_text="Si esta cuenta ES un cargo de mora, aquí se guarda la cuenta "
                   "original vencida que lo generó. Cada cuenta original tiene como "
                   "máximo UNA cuenta de mora asociada, que se recalcula completa en "
                   "cada corrida (nunca se suma a la anterior, para no duplicar el "
                   "interés mes a mes).",
    )


    objects = CuentaPorCobrarEstudianteManager()

    @property
    def monto_pagado_actual(self):
        if self.pk:
            # Excluimos pagos ANULADOS (p. ej. revertidos por una Nota Crédito):
            # no cuentan en el saldo, pero quedan en el historial.
            return self.pagos.filter(anulado=False).aggregate(
                total_pagado=Sum('valor_pagado')
            )['total_pagado'] or Decimal('0.00')
        return Decimal('0.00')

    @property
    def saldo_pendiente(self):
        return (self.monto_asignado if self.monto_asignado is not None else Decimal('0.00')) - self.monto_pagado_actual

    # --- INICIO DE LA CORRECCIÓN ---
    # Añade esta nueva propiedad aquí
    @property
    def esta_vencida(self):
        """
        Devuelve True si la cuenta no está pagada y su fecha de vencimiento ya pasó.
        Esta propiedad se calcula en tiempo real y no depende del estado guardado en la BD.
        """
        if self.estado == 'PAGADO':
            return False
        return self.fecha_vencimiento_especifica < timezone.now().date()
    # --- FIN DE LA CORRECCIÓN --- 

    # --- ✅ MÉTODO SAVE CORREGIDO Y UNIFICADO ---
    def save(self, *args, **kwargs):
        # 1. Asigna la institución (lógica de la primera definición)
        if not self.institucion_id and self.estudiante:
            self.institucion = self.estudiante.institucion

        # 2. Asigna el número de factura si es un objeto nuevo
        if not self.pk:
            if self.institucion: # Asegurarse de que la institución esté definida
                self.numero_documento = ConsecutivoDocumento.obtener_siguiente(self.institucion.pk, 'factura_venta')

        # 3. Asigna el año y mes a partir de la fecha de vencimiento
        if self.fecha_vencimiento_especifica:
            if not self.año:
                self.año = self.fecha_vencimiento_especifica.year
            if not self.mes:
                self.mes = self.fecha_vencimiento_especifica.month
        
        # 4. Actualiza el estado basado en el saldo
        # Esta lógica se ejecutará antes de guardar, asegurando que el estado sea correcto.
        self._update_estado_based_on_saldo()

        # 5. Llama a super().save() UNA SOLA VEZ al final
        super().save(*args, **kwargs)

    def _update_estado_based_on_saldo(self):
        # Esta función no cambia, está bien
        if self.estado != 'ANULADO':
            saldo = self.saldo_pendiente
            if saldo <= Decimal('0.00') and self.monto_asignado > Decimal('0.00'):
                self.estado = 'PAGADO'
            elif self.monto_pagado_actual > Decimal('0.00') and saldo > Decimal('0.00'):
                self.estado = 'PAGADO_PARCIAL'
            elif self.fecha_vencimiento_especifica and self.fecha_vencimiento_especifica < timezone.localdate() and saldo > Decimal('0.00'):
                self.estado = 'VENCIDO'
            else:
                self.estado = 'PENDIENTE'

    def __str__(self):
        return f"Cuenta ID: {self.pk} por {self.concepto_pago.nombre_concepto} - Saldo: ${self.saldo_pendiente:.2f}"

    class Meta:
        verbose_name = "Cuenta por Cobrar a Estudiante"
        verbose_name_plural = "Cuentas por Cobrar a Estudiantes"
        ordering = ['-fecha_vencimiento_especifica']
        permissions = [("ver_cuentas_por_cobrar", "Puede ver el listado de cuentas por cobrar")]
        constraints = [
            # La unicidad original (estudiante+concepto+año+mes) solo aplica a
            # cuentas "normales"; una cuenta de MORA (cuenta_origen_mora no nulo)
            # queda fuera de esta regla y usa la suya propia (una sola cuenta de
            # mora por cuenta original), porque dos cuentas distintas del mismo
            # estudiante pueden generar mora en el mismo mes calendario.
            models.UniqueConstraint(
                fields=['estudiante', 'concepto_pago', 'año', 'mes'],
                condition=models.Q(cuenta_origen_mora__isnull=True),
                name='unique_estudiante_concepto_anio_mes_sin_mora',
            ),
            models.UniqueConstraint(
                fields=['cuenta_origen_mora'],
                condition=models.Q(cuenta_origen_mora__isnull=False),
                name='unique_cuenta_origen_mora',
            ),
        ]

        


class PagoRegistrado(models.Model):
    METODOS_PAGO = [
        ('EFECTIVO', 'Efectivo'),
        ('TRANSFERENCIA', 'Transferencia Bancaria'),
        ('TARJETA_DEBITO', 'Tarjeta de Débito'),
        ('TARJETA_CREDITO', 'Tarjeta de Crédito'),
        ('PSE', 'PSE (Pagos Seguros en Línea)'),
        ('MERCADO_PAGO', 'Mercado Pago'),  # Opción añadida
        ('OTRO', 'Otro'),
    ]

    cuenta = models.ForeignKey(CuentaPorCobrarEstudiante, on_delete=models.PROTECT, related_name='pagos', verbose_name="Cuenta Asociada")
    estudiante = models.ForeignKey('gestion_academica.Estudiante', on_delete=models.PROTECT, related_name='pagos_realizados', verbose_name="Estudiante que Paga")
    fecha_pago = models.DateField(verbose_name="Fecha del Pago", default=timezone.now)
    valor_pagado = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Valor Pagado")
    metodo_pago = models.CharField(max_length=20, choices=METODOS_PAGO, verbose_name="Método de Pago")
    referencia_transaccion = models.CharField(max_length=100, blank=True, null=True, verbose_name="Referencia de la Transacción")
    observacion = models.TextField(blank=True, null=True, verbose_name="Observación del Pago")
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='pagos_registrados_por_usuario', verbose_name="Registrado por (Admin)")
    fecha_registro_sistema = models.DateTimeField(auto_now_add=True, verbose_name="Fecha de Registro en Sistema")
    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE, editable=False)
    numero_documento = models.PositiveIntegerField(
        null=True, blank=True, editable=False,
        verbose_name="Número de Recibo"
    )
    # Anulación contable (p. ej. al emitir una Nota Crédito de anulación).
    # No se borra el pago: se marca anulado y deja de contar en el saldo.
    anulado = models.BooleanField(default=False, verbose_name="Anulado")
    anulado_en = models.DateTimeField(null=True, blank=True, verbose_name="Fecha de anulación")
    anulado_motivo = models.CharField(max_length=255, blank=True, verbose_name="Motivo de anulación")

    def save(self, *args, **kwargs):
        if not self.institucion_id and self.cuenta:
            self.institucion = self.cuenta.institucion

        if not self.pk:  # Solo al crear
            # El número de recibo (consecutivo) se genera ÚNICAMENTE para pagos
            # en EFECTIVO: son los que se registran manualmente y necesitan un
            # número de recibo formal para imprimir. Los demás métodos
            # (transferencia, tarjeta, PSE, Mercado Pago) ya traen su propia
            # referencia de transacción y NO consumen el consecutivo de efectivo.
            if self.metodo_pago == 'EFECTIVO':
                self.numero_documento = ConsecutivoDocumento.obtener_siguiente(
                    self.institucion.pk, 'recibo_efectivo'
                )

        super().save(*args, **kwargs)

    def __str__(self):
        return f'Pago de ${self.valor_pagado:.2f} para cuenta #{self.cuenta.id} por Estudiante ID: {self.estudiante.pk}'

    class Meta:
        verbose_name = "Pago Registrado"
        verbose_name_plural = "Pagos Registrados"
        ordering = ['-fecha_registro_sistema']
        permissions = [
            ("puede_editar_pago", "Puede editar pagos registrados"),
            ("puede_eliminar_pago", "Puede eliminar pagos registrados"),
        ]
        constraints = [
            # Por institución, no global: dos colegios distintos son clientes
            # de Mercado Pago independientes y pueden recibir ids/referencias
            # que coincidan por casualidad (o un dato manual mal puesto en un
            # colegio) sin que eso deba bloquear el pago real del otro colegio.
            models.UniqueConstraint(
                fields=['institucion', 'referencia_transaccion'],
                condition=models.Q(referencia_transaccion__isnull=False) & ~models.Q(referencia_transaccion=''),
                name='unique_referencia_transaccion_non_empty_por_institucion',
            )
        ]
        indexes = [
            # Reportes financieros por rango de fechas dentro de una institución.
            models.Index(fields=['institucion', 'fecha_pago'], name='pago_inst_fecha_idx'),
        ]


@receiver([post_save, post_delete], sender=PagoRegistrado)
def actualizar_estado_de_cuenta_asociada(sender, instance, **kwargs):
    """
    Cada vez que un pago se crea, edita o elimina, esta señal se asegura
    de que el estado de la 'CuentaPorCobrarEstudiante' padre se actualice.
    """
    # Usamos try-except para evitar errores si la cuenta se borra en cascada
    try:
        cuenta_a_actualizar = instance.cuenta
        cuenta_a_actualizar.save()  # Esto llamará al método save() y a _update_estado_based_on_saldo()
    except CuentaPorCobrarEstudiante.DoesNotExist:
        pass # La cuenta ya no existe, no hay nada que hacer.

class TipoGasto(models.Model):
    nombre = models.CharField(max_length=100, verbose_name="Nombre del Tipo de Gasto")
    descripcion = models.TextField(blank=True, null=True, verbose_name="Descripción Adicional")
    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE, verbose_name="Institución")

    def __str__(self):
        return f"{self.nombre} ({self.institucion.nombre})"

    class Meta:
        verbose_name = "Tipo de Gasto"
        verbose_name_plural = "Tipos de Gastos"
        ordering = ['nombre']
        unique_together = ('nombre', 'institucion')


class CategoriaGasto(models.Model):
    # --- CAMPO AÑADIDO ---
    tipo_gasto = models.ForeignKey(
        TipoGasto, 
        on_delete=models.PROTECT, 
        related_name='categorias',
        verbose_name="Tipo de Gasto al que Pertenece"
    )
    # --- FIN DEL CAMPO AÑADIDO ---
    
    nombre = models.CharField(max_length=100, verbose_name="Nombre de la Categoría")
    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE)

    cuenta_contable = models.ForeignKey(
        CuentaContable, 
        on_delete=models.SET_NULL, 
        null=True, blank=True,
        limit_choices_to={'tipo': 'GASTO'}, 
        verbose_name="Cuenta Contable (PUC)"
    )

    def __str__(self):
        return f"{self.tipo_gasto.nombre} > {self.nombre}"

    class Meta:
        verbose_name = "Categoría de Gasto"
        verbose_name_plural = "Categorías de Gastos"
        # La unicidad ahora debería ser dentro de un tipo de gasto
        unique_together = ('nombre', 'tipo_gasto', 'institucion')


class Proveedor(models.Model):
    nombre = models.CharField(max_length=200, verbose_name="Nombre o Razón Social")
    nit_o_cedula = models.CharField(max_length=20, blank=True, null=True, verbose_name="NIT o Cédula")
    telefono = models.CharField(max_length=20, blank=True, null=True)
    email = models.EmailField(blank=True, null=True, verbose_name="Correo Electrónico")
    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE)

    def __str__(self):
        return self.nombre

    class Meta:
        verbose_name = "Proveedor"
        verbose_name_plural = "Proveedores"


class Gasto(models.Model):
    descripcion = models.CharField(max_length=255, verbose_name="Descripción del Gasto")
    monto = models.DecimalField(max_digits=12, decimal_places=2)
    fecha_gasto = models.DateField(default=timezone.now, verbose_name="Fecha del Gasto")
    categoria = models.ForeignKey(CategoriaGasto, on_delete=models.PROTECT, verbose_name="Categoría")
    proveedor = models.ForeignKey(Proveedor, on_delete=models.SET_NULL, null=True, blank=True)
    comprobante = models.FileField(upload_to='comprobantes_gastos/', blank=True, null=True, verbose_name="Comprobante (Factura/Recibo)")
    registrado_por = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE, editable=False)
    numero_documento = models.PositiveIntegerField(
        null=True, blank=True, editable=False,
        verbose_name="Número de Comprobante"
    )

    def __str__(self):
        return f"{self.descripcion} - ${self.monto}"

    def save(self, *args, **kwargs):
        if not self.pk: # Solo al crear
            self.numero_documento = ConsecutivoDocumento.obtener_siguiente(self.institucion.pk, 'comprobante_egreso')
        super().save(*args, **kwargs)    

    class Meta:
        verbose_name = "Gasto"
        verbose_name_plural = "Gastos"
        ordering = ['-fecha_gasto']

class GastoListView(LoginRequiredMixin, ListView):
    model = Gasto
    template_name = 'finanzas/listado_gastos.html'  # Asegúrate de que la plantilla exista
    context_object_name = 'gastos'

    def get_queryset(self):
        return Gasto.objects.filter(institucion=self.request.user.institucion_asociada)        

class Descuento(models.Model):
    class TipoDescuento(models.TextChoices):
        PORCENTAJE = 'PORCENTAJE', 'Porcentaje (%)'
        VALOR_FIJO = 'VALOR_FIJO', 'Valor Fijo ($)'

    nombre = models.CharField(max_length=150, verbose_name="Nombre del Descuento o Beca")
    tipo = models.CharField(max_length=20, choices=TipoDescuento.choices, default=TipoDescuento.PORCENTAJE)
    valor = models.DecimalField(
        max_digits=10, decimal_places=2,
        help_text="El porcentaje (ej: 10.00 para 10%) o el valor fijo en pesos."
    )
    # A qué conceptos de pago se puede aplicar este descuento (ej: solo a pensiones)
    conceptos_aplicables = models.ManyToManyField('ConceptoPago', blank=True)
    activo = models.BooleanField(default=True)
    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE)

    def __str__(self):
        if self.tipo == self.TipoDescuento.PORCENTAJE:
            return f"{self.nombre} ({self.valor}%)"
        return f"{self.nombre} (${self.valor})"

    class Meta:
        verbose_name = "Descuento o Beca"
        verbose_name_plural = "Descuentos y Becas"

class ConsecutivoDocumento(models.Model):
    institucion = models.ForeignKey(InstitucionEducativa, on_delete=models.CASCADE)
    tipo_documento = models.CharField(max_length=50, verbose_name="Tipo de Documento")
    siguiente_numero = models.PositiveIntegerField(default=1)

    class Meta:
        unique_together = ('institucion', 'tipo_documento')

    @classmethod
    def obtener_siguiente(cls, institucion_id, tipo):
        # Usamos select_for_update para bloquear la fila y evitar que dos procesos obtengan el mismo número
        with transaction.atomic():
            consecutivo, created = cls.objects.select_for_update().get_or_create(
                institucion_id=institucion_id,
                tipo_documento=tipo,
                defaults={'siguiente_numero': 1}
            )
            numero_actual = consecutivo.siguiente_numero
            consecutivo.siguiente_numero += 1
            consecutivo.save()
            return numero_actual     

class ItemCuenta(models.Model):
    institucion = models.ForeignKey(
        'finanzas.InstitucionEducativa',
        on_delete=models.CASCADE,
        related_name='items_cuenta',
    )
    cuenta = models.ForeignKey('CuentaPorCobrarEstudiante', on_delete=models.CASCADE, related_name='items')
    descripcion = models.CharField(max_length=255, verbose_name="Descripción")
    valor = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Valor")

    def save(self, *args, **kwargs):
        # Denormaliza la institución desde la cuenta (aislamiento multi-institución):
        # permite filtrar ItemCuenta directamente por institución sin un join.
        if self.institucion_id is None and self.cuenta_id is not None:
            self.institucion_id = self.cuenta.institucion_id
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.descripcion}: ${self.valor}"

    class Meta:
        verbose_name = "Ítem de Cuenta"
        verbose_name_plural = "Ítems de Cuenta"


class ReciboRecaudoBancario(models.Model):
    """Recibo consolidado con código de barras GS1-128 (recaudo
    referenciado) para pagar en efectivo en las oficinas del banco de la
    institución. Se genera una vez por estudiante por corrida de
    Facturación Masiva, consolidando TODO lo que el estudiante tenga
    pendiente en ese momento (no solo la cuenta del mes en curso) —
    igual que el modelo real de recibo bancario que lo originó."""

    institucion = models.ForeignKey(
        InstitucionEducativa, on_delete=models.CASCADE,
        related_name='recibos_recaudo_bancario', verbose_name="Institución",
    )
    estudiante = models.ForeignKey(
        'gestion_academica.Estudiante', on_delete=models.PROTECT,
        related_name='recibos_recaudo_bancario', verbose_name="Estudiante",
    )
    referencia = models.CharField(max_length=25, editable=False, verbose_name="Referencia de pago")
    monto_total = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="Monto total")
    fecha_limite = models.DateField(verbose_name="Fecha límite de pago")
    cuentas = models.ManyToManyField(
        'CuentaPorCobrarEstudiante', related_name='recibos_recaudo_bancario',
        verbose_name="Cuentas incluidas",
    )
    año = models.PositiveIntegerField(verbose_name="Año")
    mes = models.PositiveSmallIntegerField(verbose_name="Mes")
    generado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Recibo de Recaudo Bancario"
        verbose_name_plural = "Recibos de Recaudo Bancario"
        unique_together = ('estudiante', 'año', 'mes')
        ordering = ['-año', '-mes']

    def __str__(self):
        return f"Recibo {self.referencia} — {self.estudiante} (${self.monto_total})"


class AuditoriaExportacionContable(models.Model):
    """
    Registro de cada exportación contable generada (trazabilidad para auditoría interna).
    """

    institucion = models.ForeignKey(
        InstitucionEducativa,
        on_delete=models.CASCADE,
        related_name="auditorias_exportacion_contable",
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="exportaciones_contables_generadas",
    )
    creado = models.DateTimeField(auto_now_add=True)
    fecha_inicio = models.DateField()
    fecha_fin = models.DateField()
    tipo_transaccion = models.CharField(max_length=24)
    formato = models.CharField(max_length=8)
    periodo_academico = models.ForeignKey(
        "gestion_academica.PeriodoAcademico",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    registros = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-creado"]
        verbose_name = "Auditoría de exportación contable"
        verbose_name_plural = "Auditorías de exportación contable"

    def __str__(self):
        return f"{self.institucion} {self.fecha_inicio}–{self.fecha_fin} ({self.creado:%Y-%m-%d %H:%M})"


# ============================================================================
# AUDITORÍA Y SEGURIDAD DE INTEGRACIÓN MERCADO PAGO (Fase 3)
# ============================================================================
# Plataforma multi-tenant: cada InstitucionEducativa tiene credenciales propias
# de Mercado Pago (test/prod + webhook secret). Estos modelos permiten:
#   1. Garantizar idempotencia ante reintentos de notificaciones (MP suele
#      reenviar el mismo evento varias veces).
#   2. Auditar cada llamada al SDK (latencia, errores, intentos, tenant).
#   3. Investigar disputas: para cada `data_id` del webhook tenemos el evento
#      original, la firma, el resultado HTTP devuelto y el pago resultante.

class WebhookEventoMercadoPago(models.Model):
    """Cada notificación POST entrante de Mercado Pago queda registrada.

    Aislamiento SaaS: ``unique_together(institucion, data_id, payload_hash)``
    garantiza que el mismo evento no se procese dos veces dentro de una
    institución, pero el mismo data_id en otra institución (caso real cuando
    dos tenants comparten infraestructura de pruebas) sí se permite.
    """

    institucion = models.ForeignKey(
        InstitucionEducativa,
        on_delete=models.CASCADE,
        related_name="webhooks_mercadopago",
        verbose_name="Institución",
    )
    data_id = models.CharField(
        max_length=64,
        verbose_name="data.id de Mercado Pago",
        help_text="ID del recurso (payment/merchant_order) notificado.",
    )
    tipo = models.CharField(
        max_length=32, blank=True,
        verbose_name="type",
        help_text="Campo `type` del payload (payment, merchant_order, etc.).",
    )
    payload_hash = models.CharField(
        max_length=64,
        verbose_name="SHA-256 del payload",
        help_text="Hash del body bruto: detecta reenvíos exactos del proveedor.",
    )
    x_request_id = models.CharField(max_length=128, blank=True)
    x_signature = models.CharField(max_length=255, blank=True)
    firma_valida = models.BooleanField(default=False)

    payload_resumen = models.JSONField(
        default=dict, blank=True,
        verbose_name="Resumen del payload",
        help_text="Subset auditable del payload (sin datos sensibles).",
    )
    estado_http_devuelto = models.PositiveSmallIntegerField(default=0)
    procesado_ok = models.BooleanField(default=False)
    error_mensaje = models.TextField(blank=True)

    pago_registrado = models.ForeignKey(
        "PagoRegistrado",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="webhook_eventos",
    )
    cuenta = models.ForeignKey(
        "CuentaPorCobrarEstudiante",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="webhook_eventos",
    )

    fecha_recepcion = models.DateTimeField(auto_now_add=True)
    fecha_procesamiento = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Evento webhook Mercado Pago"
        verbose_name_plural = "Eventos webhook Mercado Pago"
        ordering = ["-fecha_recepcion"]
        constraints = [
            models.UniqueConstraint(
                fields=["institucion", "data_id", "payload_hash"],
                name="webhook_mp_unico_por_inst_dataid_hash",
            ),
        ]
        indexes = [
            models.Index(fields=["institucion", "-fecha_recepcion"]),
            models.Index(fields=["data_id"]),
            models.Index(fields=["procesado_ok"]),
        ]

    def __str__(self):
        return (
            f"WebhookMP inst={self.institucion_id} data_id={self.data_id} "
            f"http={self.estado_http_devuelto}"
        )


class LlamadaMercadoPago(models.Model):
    """Auditoría de cada llamada outbound al SDK de Mercado Pago.

    Permite responder preguntas como:
      - ¿Cuántos timeouts tuvimos esta semana en `payment.get`?
      - ¿Cuál fue la latencia p95 al crear preferencias para la institución X?
      - ¿Qué error devolvió MP cuando un usuario reportó "no pude pagar"?
    """

    class Accion(models.TextChoices):
        PREFERENCE_CREATE = "preference.create", "Crear preferencia"
        PAYMENT_GET = "payment.get", "Consultar pago"
        PAYMENT_SEARCH = "payment.search", "Buscar pagos"
        OTRO = "otro", "Otro"

    institucion = models.ForeignKey(
        InstitucionEducativa,
        on_delete=models.CASCADE,
        related_name="llamadas_mercadopago",
    )
    accion = models.CharField(
        max_length=32, choices=Accion.choices,
        verbose_name="Acción",
    )
    external_reference = models.CharField(max_length=128, blank=True)
    monto = models.DecimalField(
        max_digits=12, decimal_places=2,
        null=True, blank=True,
    )
    cuenta = models.ForeignKey(
        "CuentaPorCobrarEstudiante",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="llamadas_mercadopago",
    )
    intento = models.PositiveSmallIntegerField(default=1)
    latencia_ms = models.PositiveIntegerField(default=0)
    estado_http = models.PositiveSmallIntegerField(default=0)
    exito = models.BooleanField(default=False)
    error_mensaje = models.TextField(blank=True)

    request_resumen = models.JSONField(default=dict, blank=True)
    response_resumen = models.JSONField(default=dict, blank=True)

    modo_produccion = models.BooleanField(default=False)
    fecha = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Llamada Mercado Pago"
        verbose_name_plural = "Llamadas Mercado Pago"
        ordering = ["-fecha"]
        indexes = [
            models.Index(fields=["institucion", "-fecha"]),
            models.Index(fields=["accion", "exito"]),
            models.Index(fields=["external_reference"]),
        ]

    def __str__(self):
        return (
            f"MP {self.accion} inst={self.institucion_id} "
            f"http={self.estado_http} exito={self.exito} ({self.latencia_ms}ms)"
        )


# ---------------------------------------------------------------------------
# Health-check del super-admin (dashboard de mantenimiento)
# ---------------------------------------------------------------------------

class EjecucionHealthCheck(models.Model):
    """Registro auditado de cada ejecución del health-check desde el dashboard.

    El comando CLI (`manage.py verificar_admisiones_health`) NO crea registros
    aquí; solo lo hacen las ejecuciones que el super-admin dispara desde el
    dashboard de mantenimiento (vía Celery + WebSocket).
    """

    class Estado(models.TextChoices):
        PENDIENTE = "PENDIENTE", "Pendiente"
        EJECUTANDO = "EJECUTANDO", "Ejecutando"
        OK = "OK", "OK"
        WARN = "WARN", "Con advertencias"
        ERROR = "ERROR", "Con errores"
        FALLIDO = "FALLIDO", "Fallido (excepción interna)"

    iniciado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="ejecuciones_healthcheck",
        verbose_name="Iniciado por",
    )
    institucion_filtro = models.ForeignKey(
        "InstitucionEducativa",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="ejecuciones_healthcheck",
        verbose_name="Filtro de institución",
        help_text="Si se especifica, el check se restringe a esta institución.",
    )
    iniciado_at = models.DateTimeField(auto_now_add=True, verbose_name="Iniciado en")
    terminado_at = models.DateTimeField(null=True, blank=True, verbose_name="Terminado en")
    estado = models.CharField(
        max_length=20, choices=Estado.choices, default=Estado.PENDIENTE,
    )
    task_id = models.CharField(
        max_length=255, blank=True, default="",
        help_text="ID de la tarea Celery asociada.",
    )
    errores_count = models.PositiveIntegerField(default=0)
    warnings_count = models.PositiveIntegerField(default=0)
    pasos_completados = models.PositiveSmallIntegerField(default=0)
    eventos = models.JSONField(
        default=list, blank=True,
        help_text="Lista de eventos generados por el health-check (cada uno con nivel/mensaje/paso).",
    )
    error_excepcion = models.TextField(
        blank=True,
        help_text="Si la tarea falló por excepción interna, traceback resumido.",
    )

    class Meta:
        verbose_name = "Ejecución de Health-Check"
        verbose_name_plural = "Ejecuciones de Health-Check"
        ordering = ["-iniciado_at"]
        indexes = [
            models.Index(fields=["-iniciado_at"]),
            models.Index(fields=["estado"]),
        ]

    def __str__(self):
        return f"HealthCheck #{self.pk} {self.estado} ({self.iniciado_at:%Y-%m-%d %H:%M})"

    @property
    def duracion_segundos(self):
        if not self.terminado_at:
            return None
        return int((self.terminado_at - self.iniciado_at).total_seconds())

    @property
    def en_curso(self):
        return self.estado in (self.Estado.PENDIENTE, self.Estado.EJECUTANDO)

class AuditoriaAccionPago(models.Model):
    ACCIONES = [
        ('EDICION', 'Edición de pago'),
        ('ELIMINACION', 'Eliminación de pago'),
        ('ANULACION', 'Anulación contable (NC)'),
        ('CASTIGO', 'Castigo de cartera'),
    ]
    institucion = models.ForeignKey(
        InstitucionEducativa, on_delete=models.CASCADE,
        verbose_name="Institución"
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name="Usuario que realizó la acción"
    )
    accion = models.CharField(max_length=20, choices=ACCIONES, verbose_name="Acción")
    pago_id = models.IntegerField(verbose_name="ID del pago afectado")
    estudiante = models.ForeignKey(
        'gestion_academica.Estudiante', on_delete=models.SET_NULL,
        null=True, blank=True, verbose_name="Estudiante"
    )
    cuenta_id = models.IntegerField(null=True, blank=True, verbose_name="ID cuenta por cobrar")
    valor_pago = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    metodo_pago = models.CharField(max_length=20, blank=True)
    detalle = models.TextField(blank=True, verbose_name="Detalle del cambio")
    datos_anteriores = models.JSONField(null=True, blank=True, verbose_name="Estado anterior (JSON)")
    fecha = models.DateTimeField(auto_now_add=True, verbose_name="Fecha y hora")

    class Meta:
        verbose_name = "Auditoría de Acción sobre Pago"
        verbose_name_plural = "Auditorías de Acciones sobre Pagos"
        ordering = ['-fecha']

    def __str__(self):
        return f"{self.get_accion_display()} — Pago #{self.pago_id} ({self.fecha:%Y-%m-%d %H:%M})"


class ConsumoIA(models.Model):
    """Medidor de consumo de IA por institución y mes (Gemini + Claude).

    Se acumula por cada llamada: operaciones, tokens y costo estimado (COP).
    Sirve para el tope mensual y para el panel de consumo del superadmin.
    """
    institucion = models.ForeignKey(
        'finanzas.InstitucionEducativa', on_delete=models.CASCADE,
        related_name='consumos_ia', verbose_name="Institución",
    )
    anio = models.PositiveIntegerField(verbose_name="Año")
    mes = models.PositiveSmallIntegerField(verbose_name="Mes")
    operaciones = models.PositiveIntegerField(default=0, verbose_name="Operaciones de IA")
    tokens_in = models.BigIntegerField(default=0, verbose_name="Tokens de entrada")
    tokens_out = models.BigIntegerField(default=0, verbose_name="Tokens de salida")
    costo_estimado_cop = models.DecimalField(
        max_digits=14, decimal_places=2, default=0, verbose_name="Costo estimado (COP)",
    )
    actualizado = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Consumo de IA"
        verbose_name_plural = "Consumos de IA"
        ordering = ['-anio', '-mes', 'institucion']
        constraints = [
            models.UniqueConstraint(fields=['institucion', 'anio', 'mes'], name='uniq_consumo_ia_inst_mes'),
        ]

    def __str__(self):
        return f"IA {self.institucion} {self.anio}-{self.mes:02d}: ${self.costo_estimado_cop} COP"
