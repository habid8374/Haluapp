from django.db import migrations


# El grupo `coordinadores` (migraciones 0039/0100) solo recibió
# `view_registroasistenciadocente`. Pero las vistas que realmente permiten
# TOMAR asistencia de docentes (`registrar_asistencia_docente_api`,
# `escaner_asistencia_docente`) exigen `add_registroasistenciadocente` con
# `@permission_required`. Como ningún grupo documentado otorga ese
# permiso, ningún coordinador/rector/administrador real (solo
# `is_superuser`) podía usar el botón "Tomar Asistencia de Docentes" —
# existía en la interfaz pero devolvía 403 a cualquier usuario del colegio.
# Esta migración cierra ese hueco.

def _ensure_permissions_exist():
    try:
        from django.apps import apps as global_apps
        from django.contrib.auth.management import create_permissions
    except Exception:
        return
    try:
        create_permissions(global_apps.get_app_config('gestion_academica'), verbosity=0)
    except Exception:
        pass


def _get_permission(Permission, app_label, model, codename):
    try:
        return Permission.objects.get(
            content_type__app_label=app_label,
            content_type__model=model,
            codename=codename,
        )
    except Permission.DoesNotExist:
        return None


def otorgar_permiso(apps, schema_editor):
    _ensure_permissions_exist()

    Group = apps.get_model('auth', 'Group')
    Permission = apps.get_model('auth', 'Permission')

    try:
        coordinadores = Group.objects.get(name='coordinadores')
    except Group.DoesNotExist:
        return

    permiso = _get_permission(
        Permission, 'gestion_academica', 'registroasistenciadocente', 'add_registroasistenciadocente',
    )
    if permiso:
        coordinadores.permissions.add(permiso)


def quitar_permiso(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    Permission = apps.get_model('auth', 'Permission')
    try:
        coordinadores = Group.objects.get(name='coordinadores')
    except Group.DoesNotExist:
        return
    permiso = _get_permission(
        Permission, 'gestion_academica', 'registroasistenciadocente', 'add_registroasistenciadocente',
    )
    if permiso:
        coordinadores.permissions.remove(permiso)


class Migration(migrations.Migration):

    dependencies = [
        ('gestion_academica', '0109_alter_accioncaso_evidencia_and_more'),
    ]

    operations = [
        migrations.RunPython(otorgar_permiso, quitar_permiso),
    ]
