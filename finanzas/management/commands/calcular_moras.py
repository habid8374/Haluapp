# finanzas/management/commands/calcular_moras.py

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.db import transaction
from finanzas.models import CuentaPorCobrarEstudiante
from finanzas.services import calcular_y_aplicar_moras


class Command(BaseCommand):
    help = 'Calcula y genera cargos por mora para cuentas vencidas que lo permitan.'

    @transaction.atomic
    def handle(self, *args, **options):
        self.stdout.write(self.style.SUCCESS("--- Iniciando cálculo de moras ---"))

        today = timezone.now().date()

        # Cuentas vencidas (o con pago parcial pero todavía con saldo) que
        # permiten mora, de estudiantes activos, de cualquier institución.
        cuentas_candidatas = CuentaPorCobrarEstudiante.objects.filter(
            estado__in=['VENCIDO', 'PAGADO_PARCIAL'],
            concepto_pago__permite_mora=True,
            concepto_pago__porcentaje_mora_mensual__isnull=False,
            estudiante__activo=True,
        )

        resultado = calcular_y_aplicar_moras(cuentas_candidatas, hoy=today)

        for nombre_inst in sorted(resultado.instituciones_sin_concepto):
            self.stdout.write(self.style.WARNING(
                f"  - Omitiendo institución '{nombre_inst}': No tiene un 'Concepto de Pago' "
                "llamado 'Intereses por Mora'."
            ))

        self.stdout.write(self.style.SUCCESS(f"  - {resultado.resumen()}"))
        self.stdout.write(self.style.SUCCESS("--- Cálculo de moras finalizado ---"))
