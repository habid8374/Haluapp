"""
recursos_educativos/models.py
==============================
Modelos para el módulo de Recursos Educativos 3D — Cuerpo Humano.

Multi-institución: TODOS los modelos filtran por `institucion` (FK →
finanzas.InstitucionEducativa) para respetar el aislamiento multi-tenant.

Flujo:
  Docente crea ActividadCalificable (existente) + RecursoEducativo3D (nuevo).
  Estudiante abre el visor → se registra EntregaRecurso3D.
  Al completar el Studio (13/13 piezas) → se escribe Calificacion automáticamente.
"""
import decimal

from django.db import models, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class RecursoEducativo3D(models.Model):
    """
    Extiende una ActividadCalificable existente con el modo del visor 3D.
    El OneToOne garantiza que cada actividad tiene como máximo un recurso 3D.
    """

    MODO_GALERIA = 'galeria'
    MODO_STUDIO  = 'studio'
    MODO_AMBOS   = 'ambos'

    MODO_CHOICES = [
        (MODO_GALERIA, _('Solo Galería')),
        (MODO_STUDIO,  _('Solo Studio')),
        (MODO_AMBOS,   _('Galería + Studio')),
    ]

    TOTAL_PIEZAS = 13  # Órganos del cuerpo humano incluidos en el Studio

    # IDs canónicos de las 13 piezas (deben coincidir con ORDER en
    # static/recursos_educativos/cuerpo-humano/js/studio.js). El servidor solo
    # acepta estos IDs al registrar progreso — así el navegador no puede
    # autocalificarse enviando directamente piezas_colocadas=13.
    PIEZAS_VALIDAS = frozenset({
        'cerebro', 'nasofaringe', 'tiroides', 'timo', 'pulmones', 'corazon',
        'higado', 'estomago', 'pancreas', 'rinones', 'intestinos', 'vejiga', 'femenino',
    })

    actividad = models.OneToOneField(
        'gestion_academica.ActividadCalificable',
        on_delete=models.CASCADE,
        related_name='recurso_3d',
        verbose_name=_('Actividad Calificable'),
    )
    modo = models.CharField(
        max_length=10,
        choices=MODO_CHOICES,
        default=MODO_AMBOS,
        verbose_name=_('Modo del Recurso'),
    )
    valor_maximo = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=decimal.Decimal('5.00'),
        verbose_name=_('Nota Máxima'),
        help_text=_('Nota máxima que puede obtener el estudiante (ej: 5.00)'),
    )
    institucion = models.ForeignKey(
        'finanzas.InstitucionEducativa',
        on_delete=models.CASCADE,
        verbose_name=_('Institución'),
        related_name='recursos_3d',
    )

    class Meta:
        verbose_name = _('Recurso Educativo 3D')
        verbose_name_plural = _('Recursos Educativos 3D')
        ordering = ['-actividad__fecha_publicacion']

    def __str__(self):
        return f"[3D] {self.actividad.titulo} — {self.get_modo_display()}"

    def tiene_galeria(self):
        return self.modo in (self.MODO_GALERIA, self.MODO_AMBOS)

    def tiene_studio(self):
        return self.modo in (self.MODO_STUDIO, self.MODO_AMBOS)

    def calcular_nota(self, piezas_colocadas: int) -> decimal.Decimal:
        """Calcula la nota proporcional según piezas colocadas."""
        if piezas_colocadas <= 0:
            return decimal.Decimal('0.00')
        ratio = decimal.Decimal(min(piezas_colocadas, self.TOTAL_PIEZAS)) / decimal.Decimal(self.TOTAL_PIEZAS)
        return (ratio * self.valor_maximo).quantize(decimal.Decimal('0.01'))


class EntregaRecurso3D(models.Model):
    """
    Registro de la actividad de un estudiante en un RecursoEducativo3D.
    Se crea al primer acceso y se actualiza conforme el estudiante avanza.
    """

    recurso = models.ForeignKey(
        RecursoEducativo3D,
        on_delete=models.CASCADE,
        related_name='entregas',
        verbose_name=_('Recurso 3D'),
    )
    estudiante = models.ForeignKey(
        'gestion_academica.Estudiante',
        on_delete=models.CASCADE,
        related_name='entregas_3d',
        verbose_name=_('Estudiante'),
    )
    piezas_colocadas = models.PositiveSmallIntegerField(
        default=0,
        verbose_name=_('Piezas Colocadas'),
        help_text=_('Número de órganos correctamente colocados en el Studio (0–13)'),
    )
    piezas_ids = models.JSONField(
        default=list, blank=True,
        verbose_name=_('IDs de piezas colocadas'),
        help_text=_('Conjunto de IDs de órganos ya registrados — fuente de verdad en servidor, no el contador.'),
    )
    completado = models.BooleanField(
        default=False,
        verbose_name=_('Studio Completado'),
    )
    fecha_inicio = models.DateTimeField(
        auto_now_add=True,
        verbose_name=_('Fecha de Primer Acceso'),
    )
    fecha_completado = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_('Fecha de Completado'),
    )
    institucion = models.ForeignKey(
        'finanzas.InstitucionEducativa',
        on_delete=models.CASCADE,
        verbose_name=_('Institución'),
        related_name='entregas_3d',
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['recurso', 'estudiante', 'institucion'],
                name='unique_entrega_por_recurso_estudiante_institucion',
            ),
        ]
        verbose_name = _('Entrega de Recurso 3D')
        verbose_name_plural = _('Entregas de Recursos 3D')
        ordering = ['-fecha_inicio']

    def __str__(self):
        estado = _('Completado') if self.completado else _('%(piezas)s/13 piezas') % {'piezas': self.piezas_colocadas}
        return f"{self.estudiante} — {self.recurso.actividad.titulo} ({estado})"

    def registrar_pieza(self, pieza_id: str) -> bool:
        """
        Registra que el estudiante colocó correctamente una pieza específica
        (su ID, no un contador que mande el navegador). Solo cuenta si
        ``pieza_id`` es uno de los 13 IDs válidos del cuerpo — así un
        estudiante no puede autocalificarse abriendo la consola del
        navegador y mandando directamente "piezas_colocadas: 13": tendría
        que nombrar, una por una, las 13 piezas reales.

        Usa select_for_update() dentro de una transacción para evitar que
        dos peticiones casi simultáneas (doble clic, dos pestañas) pierdan
        un incremento (lost update).

        Si con esta pieza se completan las 13, marca completado, escribe la
        Calificacion automática y retorna True (primera vez que se completa).
        """
        from gestion_academica.models import Calificacion

        with transaction.atomic():
            entrega = EntregaRecurso3D.objects.select_for_update().get(pk=self.pk)

            if pieza_id in RecursoEducativo3D.PIEZAS_VALIDAS:
                ids = set(entrega.piezas_ids or [])
                ids.add(pieza_id)
                entrega.piezas_ids = sorted(ids)
                entrega.piezas_colocadas = len(ids)

            primera_completacion = False
            if entrega.piezas_colocadas >= RecursoEducativo3D.TOTAL_PIEZAS and not entrega.completado:
                entrega.completado = True
                entrega.fecha_completado = timezone.now()
                primera_completacion = True

                nota = entrega.recurso.calcular_nota(entrega.piezas_colocadas)
                Calificacion.objects.update_or_create(
                    estudiante=entrega.estudiante,
                    actividad_calificable=entrega.recurso.actividad,
                    institucion=entrega.institucion,
                    defaults={
                        'valor_numerico': nota,
                        'registrada_por': None,
                        'observaciones': _('Calificación automática — Studio 3D completado.'),
                    },
                )

            entrega.save(update_fields=['piezas_ids', 'piezas_colocadas', 'completado', 'fecha_completado'])

        self.piezas_ids = entrega.piezas_ids
        self.piezas_colocadas = entrega.piezas_colocadas
        self.completado = entrega.completado
        self.fecha_completado = entrega.fecha_completado
        return primera_completacion
