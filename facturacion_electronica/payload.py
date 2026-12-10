"""Construcción del JSON de factura para Factus — ESQUEMA VALIDADO EN SANDBOX.

Probado contra https://api-sandbox.factus.com.co/v2/bills/validate (status 201).

Notas clave del esquema v2:
  * ``payment_details`` es un ARRAY: [{payment_form, payment_method_code, amount, due_date}]
    — ``due_date`` es OBLIGATORIO dentro de cada item (no basta con el
    ``payment_due_date`` de nivel raíz), formato "YYYY-MM-DD".
  * Cliente usa ``identification_document_code`` con CÓDIGOS DIAN (13=CC, 31=NIT…)
  * Ítems requieren ``unit_measure_code``, ``standard_code`` y ``taxes``:[{code, rate}]
  * Educación formal: EXCLUIDA de IVA → is_excluded=1 + taxes [{code:'01', rate:'0.00'}]
"""
from __future__ import annotations

import logging
import re
import unicodedata
from datetime import date, timedelta

from django.core.cache import cache

logger = logging.getLogger(__name__)

# ── Códigos DIAN de documento de identidad ──
DOC_CC = "13"   # Cédula de ciudadanía
DOC_NIT = "31"
DOC_TI = "12"
DOC_CE = "22"
DOC_PASAPORTE = "41"
DOC_NIT_OTRO_PAIS = "50"
DOC_CONSUMIDOR_FINAL = "13"  # por defecto CC

# ── Otros códigos (verificados en sandbox) ──
UNIT_MEASURE_CODE = "94"        # 94 = Unidad (servicio)
STANDARD_CODE = "999"           # Estándar de adopción del contribuyente
LEGAL_ORG_NATURAL = "2"         # Persona natural
LEGAL_ORG_JURIDICA = "1"        # Persona jurídica
CUSTOMER_TRIBUTE_NO_IVA = "21"  # No responsable de IVA
PRODUCT_TRIBUTE_IVA = "01"      # IVA (con rate 0.00 para excluido)

# Mapa método de pago interno -> código DIAN (verificado: 10=efectivo)
MAPA_METODO_PAGO = {
    "EFECTIVO": "10",
    "TRANSFERENCIA": "42",
    "TARJETA_DEBITO": "49",
    "TARJETA_CREDITO": "48",
    "PSE": "47",
    "MERCADO_PAGO": "48",
    "OTRO": "10",
}


def _payment_method_code(metodo_pago: str | None) -> str:
    return MAPA_METODO_PAGO.get((metodo_pago or "").upper(), "10")


# Mapa tipo de documento interno (modelo) -> código DIAN
MAPA_TIPO_DOC_DIAN = {
    "CC": "13", "TI": "12", "CE": "22", "PA": "41", "RC": "11", "NIT": "31", "OT": "13",
}


def _titular_factura(estudiante):
    """Devuelve los datos del ADQUIRIENTE (titular) de la factura.

    Prioridad: acudiente_responsable → primer familiar → el propio estudiante.
    Retorna un dict con: identification, names, email, address, phone, doc_code.
    """
    familiar = None
    if estudiante:
        familiar = getattr(estudiante, "acudiente_responsable", None)
        if not familiar:
            familiar = estudiante.familiares.first()

    if familiar:
        u = familiar.usuario
        return {
            "identification": str(familiar.documento_identidad or "222222222222"),
            "names": (u.get_full_name() if u else "") or "Acudiente",
            "email": (u.email if u else "") or "sincorreo@ejemplo.com",
            "address": familiar.direccion or "N/A",
            "phone": familiar.telefono or "",
            "doc_code": MAPA_TIPO_DOC_DIAN.get((familiar.tipo_documento or "CC").upper(), DOC_CC),
        }

    # Fallback: el estudiante (o consumidor final)
    if estudiante and estudiante.usuario:
        return {
            "identification": str(getattr(estudiante, "documento_identidad", None) or "222222222222"),
            "names": estudiante.usuario.get_full_name() or "Consumidor Final",
            "email": estudiante.usuario.email or "sincorreo@ejemplo.com",
            "address": getattr(estudiante, "direccion", "") or "N/A",
            "phone": "",
            "doc_code": MAPA_TIPO_DOC_DIAN.get((getattr(estudiante, "tipo_documento", None) or "CC").upper(), DOC_CC),
        }
    return {
        "identification": "222222222222", "names": "Consumidor Final",
        "email": "sincorreo@ejemplo.com", "address": "N/A", "phone": "", "doc_code": DOC_CC,
    }


def construir_payload_desde_pago(factura, config) -> dict:
    """Arma el JSON para POST /v2/bills/validate desde la factura interna.

    Funciona en dos modos:
      * Desde un PAGO (factura.pago): se factura el valor pagado.
      * Desde una CUENTA (factura.cuenta, sin pago): facturación al CAUSAR el
        cobro mensual (se factura el monto asignado de la cuenta).
    """
    pago = factura.pago
    cuenta = (pago.cuenta if pago else None) or factura.cuenta
    estudiante = factura.estudiante or (pago.estudiante if pago else None) or (cuenta.estudiante if cuenta else None)
    institucion = factura.institucion

    if pago:
        valor = float(pago.valor_pagado)
        metodo_code = _payment_method_code(getattr(pago, "metodo_pago", None))
        forma_pago = "1"   # contado — el dinero ya fue recibido
    else:
        valor = float(cuenta.monto_asignado) if cuenta and cuenta.monto_asignado else 0.0
        metodo_code = "10"
        forma_pago = "2"   # crédito — se factura al causar el cobro; aún no se ha cobrado
    concepto = (
        cuenta.concepto_pago.nombre_concepto
        if cuenta and cuenta.concepto_pago else "Servicio educativo"
    )

    # ── Cliente / Adquiriente = ACUDIENTE responsable (no el estudiante) ──
    titular = _titular_factura(estudiante)
    customer = {
        "identification": titular["identification"],
        "dv": "",
        "company": "",
        "trade_name": "",
        "names": titular["names"],
        "address": titular["address"] or (getattr(institucion, "direccion", "") or "N/A"),
        "email": titular["email"],
        "phone": titular["phone"] or (getattr(institucion, "telefono", "") or ""),
        "legal_organization_id": LEGAL_ORG_NATURAL,
        "tribute_id": CUSTOMER_TRIBUTE_NO_IVA,
        "identification_document_id": "3",
        "identification_document_code": titular["doc_code"],
        "municipality_id": _municipio_id(institucion, config),
    }

    # ── Vencimiento (contado) ──
    vence = (
        cuenta.fecha_vencimiento_especifica
        if cuenta and cuenta.fecha_vencimiento_especifica
        else date.today() + timedelta(days=30)
    )

    # ── Ítem: servicio educativo EXCLUIDO de IVA ──
    item = {
        "code_reference": str((cuenta.concepto_pago_id if cuenta else "EDU") or "EDU"),
        "name": concepto[:120],
        "quantity": 1,
        "discount_rate": 0,
        "price": valor,
        "tax_rate": "0.00",
        "unit_measure_id": 70,
        "unit_measure_code": UNIT_MEASURE_CODE,
        "standard_code_id": 1,
        "standard_code": STANDARD_CODE,
        "is_excluded": 1,
        "tribute_id": 1,
        "taxes": [{"code": PRODUCT_TRIBUTE_IVA, "rate": "0.00"}],
    }

    payload = {
        "numbering_range_id": config.numbering_range_id,
        "reference_code": factura.reference_code,
        "observation": f"{'Pago de' if pago else 'Cobro de'} {concepto}",
        "payment_form": forma_pago,   # "1"=contado (pago ya recibido) / "2"=crédito (por cobrar)
        "payment_due_date": vence.strftime("%Y-%m-%d"),
        "payment_method_code": metodo_code,
        "operation_type": "10",       # 10 = estándar
        "send_email": True,           # Factus envía PDF + XML al correo del acudiente
        "payment_details": [
            {
                "payment_form": forma_pago,
                "payment_method_code": metodo_code,
                "amount": valor,
                "due_date": vence.strftime("%Y-%m-%d"),
            },
        ],
        "customer": customer,
        "items": [item],
    }
    return payload


def _normalizar_nombre_municipio(s: str) -> str:
    """Quita tildes/mayúsculas/puntuación para comparar nombres de municipio
    sin depender del formato exacto (p. ej. "Bogotá" vs "BOGOTA D.C.")."""
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Z0-9]+", " ", s.upper()).strip()


def _nombre_municipio_institucion(institucion) -> str | None:
    """Mejor nombre de municipio disponible para la institución.

    Prioridad: el municipio oficial DIVIPOLA configurado en SIMAT
    (``simat_municipio_etc``, catálogo DANE ya cargado para el reporte de
    matrícula), y si no está configurado, se extrae de ``ciudad_departamento``
    (texto libre tipo "Sabanalarga - Atlántico" -> "Sabanalarga").
    """
    municipio_simat = getattr(institucion, "simat_municipio_etc", None)
    if municipio_simat and getattr(municipio_simat, "nombre", None):
        return municipio_simat.nombre
    texto = (getattr(institucion, "ciudad_departamento", "") or "").strip()
    if texto:
        return texto.split("-")[0].strip()
    return None


def _municipio_id(institucion, config=None) -> str:
    """ID de municipio que exige Factus para el ``customer`` (catálogo propio
    de Factus, ``GET /v2/municipalities`` — NO es el código DANE/DIVIPOLA).

    Se resuelve por NOMBRE contra el catálogo real de Factus (cacheado 24h en
    ``FactusClient.listar_municipios``) y el resultado final se cachea 24h
    por institución para no repetir la búsqueda en cada factura. Si no hay
    nombre de municipio configurado, no hay credenciales Factus (``config``),
    o el catálogo falla por cualquier razón, cae a "980" (Bogotá) — mismo
    comportamiento por defecto que antes — para nunca bloquear la emisión de
    la factura por esto.
    """
    nombre = _nombre_municipio_institucion(institucion)
    if not nombre or not config:
        return "980"

    cache_key = f"factus_municipio_id:{institucion.pk}:{config.ambiente}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    resultado = "980"
    try:
        from .services import FactusClient  # import local: evita ciclo de imports

        objetivo = _normalizar_nombre_municipio(nombre)
        for m in FactusClient(config).listar_municipios():
            nombre_m = _normalizar_nombre_municipio(m.get("name") or m.get("nombre") or "")
            if not nombre_m:
                continue
            if nombre_m == objetivo or objetivo in nombre_m or nombre_m in objetivo:
                candidato = str(m.get("id") if m.get("id") is not None else m.get("code") or "")
                if candidato:
                    resultado = candidato
                    break
    except Exception as exc:
        logger.warning(
            "No se pudo resolver el municipio Factus para institución %s (%s): %s",
            institucion.pk, nombre, exc,
        )

    cache.set(cache_key, resultado, 60 * 60 * 24)
    return resultado


# ── Códigos de corrección DIAN ──
CORRECCION_NOTA_CREDITO = {
    "1": "Devolución parcial de bienes o servicios",
    "2": "Anulación de la factura",
    "3": "Rebaja o descuento total o parcial",
    "4": "Ajuste de precio",
    "5": "Otros",
}
CORRECCION_NOTA_DEBITO = {
    "1": "Intereses",
    "2": "Gastos por cobrar",
    "3": "Cambio del valor",
    "4": "Otros",
}


def _customer_para_nota_debito(base_customer: dict) -> dict:
    """Convierte el ``customer`` con la forma de bills/notas-crédito (campos
    ``*_id``) a la forma que exige nota débito (campos ``*_code``), según la
    doc oficial de Factus (developers.factus.com.co/notas-debito/crear-y-validar/).
    Los VALORES (códigos DIAN de tipo de organización, tributo, municipio…)
    son los mismos catálogos; solo cambia el nombre de la clave."""
    return {
        "identification": base_customer.get("identification", ""),
        "dv": base_customer.get("dv", ""),
        "company": base_customer.get("company", ""),
        "trade_name": base_customer.get("trade_name", ""),
        "names": base_customer.get("names", ""),
        "address": base_customer.get("address") or "N/A",
        "email": base_customer.get("email", ""),
        "phone": base_customer.get("phone", ""),
        "legal_organization_code": base_customer.get("legal_organization_id", LEGAL_ORG_NATURAL),
        "tribute_code": base_customer.get("tribute_id", CUSTOMER_TRIBUTE_NO_IVA),
        "identification_document_code": base_customer.get("identification_document_code", DOC_CC),
        "municipality_code": base_customer.get("municipality_id", "980"),
        "country_code": "CO",
        "responsibilities": ["R-99-PN"],
    }


def construir_payload_nota(factura_nota, factura_origen, numbering_range_id, correction_code: str, monto=None) -> dict:
    """Arma el JSON de una nota crédito/débito a partir de la factura de origen.

    - Si ``monto`` es None: reutiliza los ítems completos de la factura original
      (caso típico de NOTA CRÉDITO total / anulación).
    - Si ``monto`` viene dado: arma un único ítem por ese valor (caso típico de
      NOTA DÉBITO: cargo adicional como interés/mora).

    NOTA DÉBITO usa un esquema de API distinto al de NOTA CRÉDITO/factura
    (``customization_id``, montos como STRING, ``customer`` con campos
    ``*_code`` en vez de ``*_id`` — ver ``_customer_para_nota_debito``), según
    developers.factus.com.co/notas-debito/crear-y-validar/. Pendiente de
    verificar contra el sandbox real de Factus antes de usarse con un colegio
    (ver facturacion_electronica/README.md §8.2).
    """
    base = factura_origen.json_enviado or {}
    base_customer = base.get("customer", {})
    metodo_code = (base.get("payment_method_code") or "10")
    # Factus exige due_date dentro de payment_details — se reutiliza el de la
    # factura original si quedó guardado, o se calcula uno por defecto.
    vence_str = base.get("payment_due_date") or (date.today() + timedelta(days=30)).strftime("%Y-%m-%d")
    es_nota_debito = factura_nota.tipo == "NOTA_DEBITO"

    if es_nota_debito:
        monto_item = float(monto) if monto is not None else 0.0
        items = [{
            "code_reference": "AJUSTE",
            "name": factura_nota.get_tipo_display(),
            "quantity": "1.00",
            "discount_rate": "0.00",
            "price": f"{monto_item:.2f}",
            "unit_measure_code": UNIT_MEASURE_CODE,
            "standard_code": STANDARD_CODE,
            "taxes": [{"code": PRODUCT_TRIBUTE_IVA, "rate": "0.00"}],
        }]
        total = monto_item
        return {
            "reference_code": factura_nota.reference_code,
            "correction_concept_code": str(correction_code),
            "customization_id": "30",   # 30 = nota débito CON referencia a factura (bill_number)
            "bill_number": factura_origen.numero,
            "numbering_range_id": numbering_range_id,
            "observation": f"{factura_nota.get_tipo_display()} sobre {factura_origen.numero}"[:500],
            "send_email": True,
            "payment_details": [
                {
                    "payment_form": "1",
                    "payment_method_code": metodo_code,
                    "amount": f"{total:.2f}",
                    "due_date": vence_str,
                },
            ],
            "customer": _customer_para_nota_debito(base_customer),
            "items": items,
        }

    # NOTA CRÉDITO — esquema ya validado en sandbox (201). SIN CAMBIOS.
    if monto is not None:
        items = [{
            "code_reference": "AJUSTE",
            "name": factura_nota.get_tipo_display(),
            "quantity": 1,
            "discount_rate": 0,
            "price": float(monto),
            "tax_rate": "0.00",
            "unit_measure_id": 70,
            "unit_measure_code": UNIT_MEASURE_CODE,
            "standard_code_id": 1,
            "standard_code": STANDARD_CODE,
            "is_excluded": 1,
            "tribute_id": 1,
            "taxes": [{"code": PRODUCT_TRIBUTE_IVA, "rate": "0.00"}],
        }]
        total = float(monto)
    else:
        items = base.get("items", [])
        total = sum(float(it.get("price", 0)) * float(it.get("quantity", 1)) for it in items) or 0.0

    return {
        "numbering_range_id": numbering_range_id,
        "reference_code": factura_nota.reference_code,
        "bill_number": factura_origen.numero,
        "correction_concept_code": str(correction_code),
        "observation": f"{factura_nota.get_tipo_display()} sobre {factura_origen.numero}",
        "send_email": True,           # Factus envía PDF + XML al correo del acudiente
        "payment_details": [
            {
                "payment_form": "1",
                "payment_method_code": metodo_code,
                "amount": total,
                "due_date": vence_str,
            },
        ],
        "customer": base_customer,
        "items": items,
    }
