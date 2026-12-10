# Copyright 2022 ForgeFlow S.L.
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import re
from datetime import datetime, timezone

from lxml import etree

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import html2plaintext

from .mrw_request import MRW_TZ, MRWRequest

MRW_NATIONAL_SERVICES = [
    ("0000", "Urgente 10"),
    ("0005", "Urgente Hoy"),
    ("0006", "Urgente Hoy Expedición"),
    ("0010", "Promociones"),
    ("0015", "Urgente 10 Expedición"),
    ("0100", "Urgente 12"),
    ("0105", "Urgente 12 Expedición"),
    ("0110", "Urgente 14"),
    ("0115", "Urgente 14 Expedición"),
    ("0120", "Urgente 22"),
    ("0200", "Urgente 19"),
    ("0205", "Urgente 19 Expediciones"),
    ("0210", "Urgente 19 Mas 40 Kilos"),
    ("0220", "48 Horas Portugal"),
    ("0230", "Bag 19"),
    ("0235", "Bag 14"),
    ("0300", "Economico"),
    ("0310", "Economico Mas 40 Kilos"),
    ("0350", "Economico Interinsular"),
    ("0370", "Marítimo Baleares"),
    ("0385", "Marítimo Canarias"),
    ("0390", "Marítimo Interinsular"),
    ("0400", "Express Documentos"),
    ("0450", "Express 2 Kilos"),
    ("0480", "Caja Express 3 Kilos"),
    ("0490", "Documentos 14"),
    ("0800", "Ecommerce"),
]

MRW_INTERNATIONAL_SERVICES = [
    ("DOC", "DOCUMENTOS"),
    ("PAC", "PAQUETES"),
    ("SC", "SUPERCITY"),
    ("EUROP", "EUROPAQ"),
    ("BOX25", "ECOBOX25"),
    ("EURO2", "EURO 2KG"),
    ("ECOMM", "ECOMMERCE"),
]

# MRW "Estado" code -> the delivery_state field added by `delivery_state`.
# Only the terminal codes are listed; every other code is a scan on the way,
# so the default is "in_transit".
MRW_TRACKING_STATES_MAP = {
    "00": "customer_delivered",  # Entregado
    "76": "customer_delivered",  # Retirado de MRW Point
    "08": "incident",  # Devuelto al remitente
    "44": "canceled_shipment",  # Emisor anula la recogida
    "99": "canceled_shipment",  # Envío cancelado
}


class DeliveryCarrier(models.Model):
    _inherit = "delivery.carrier"

    delivery_type = fields.Selection(
        selection_add=[("mrw", "MRW")], ondelete={"mrw": "set default"}
    )

    mrw_username = fields.Char(string="Username")
    mrw_password = fields.Char(string="Password")
    mrw_client_code = fields.Char(string="Client Code")
    mrw_department_code = fields.Char(string="Department Code")
    mrw_franquicia_code = fields.Char(string="Franquicia Code")
    mrw_label_top_margin = fields.Integer(default=2)
    mrw_label_left_margin = fields.Integer(default=2)

    international_shipping = fields.Boolean(default=False)

    @api.depends(
        "mrw_international_service",
        "mrw_national_service",
        "international_shipping",
    )
    def _compute_mrw_service(self):
        for item in self:
            item.mrw_service = (
                item.mrw_international_service
                if item.international_shipping
                else item.mrw_national_service
            )

    mrw_service = fields.Char(compute="_compute_mrw_service")

    mrw_international_service = fields.Selection(
        selection=MRW_INTERNATIONAL_SERVICES,
        string="MRW International Service",
        help="Set the MRW Service",
        default="PAC",
    )
    mrw_national_service = fields.Selection(
        selection=MRW_NATIONAL_SERVICES,
        string="MRW National Service",
        help="Set the MRW Service",
        default="0300",
    )

    mrw_horario_from = fields.Float()
    mrw_horario_to = fields.Float(default=23.99)

    mrw_en_franquicia = fields.Selection(
        selection=[
            ("N", "Sin recogida ni entrega en franquicia."),
            ("R", "Con recogida en franquicia."),
            ("E", "Con entrega en franquicia."),
            ("A", "Con recogida y entrega en franquicia"),
        ],
        default="N",
        help="Indicador de entrega en franquicia.",
    )

    mrw_notification_channel = fields.Selection(
        string="Notification Channel", selection=[("1", "Email"), ("2", "SMS")]
    )
    mrw_notification_type = fields.Selection(
        string="Notification Type",
        selection=[
            ("1", "Confirmación de entrega (solo SMS)"),
            ("2", "Seguimiento de envío"),
            ("3", "Aviso de entrega en franquicia"),
            ("4", "Preaviso de entrega"),
            ("5", "Confirmación de recogida (solo SMS)"),
        ],
        help="Confirmación de entrega: informa de la entrega del envío en destino."
        "Nota: Solo para SMS.\n"
        "Seguimiento de envío: informa los diferentes estados de tránsito"
        "del envío.\n"
        "Aviso de entrega en franquicia: informa al destinatario del envío"
        "que la mercancía está disponible en la franquicia de destino. Solo"
        "tendrá sentido para entrega en franquicia, y será obligatorio.\n"
        "Preaviso de entrega: informa al destinatario del envío de la fecha"
        "de entrega de la mercancía. Solo tendrá sentido cuando NO sea"
        "entrega en franquicia.\n"
        "Confirmación de recogida: informa al destinatario que el envío ha"
        "sido recogido en origen. Solo tendrá sentido cuando NO sea"
        "entrega en franquicia. Nota: Solo para SMS.\n",
    )

    mrw_reembolso = fields.Selection(
        selection=[
            ("N", "Sin reembolso"),
            ("O", "Con reembolso comisión en origen"),
            ("D", "Con reembolso comisión en destino"),
        ],
        default="N",
        help="Indicador de reembolso. El importe del reembolso será cogido"
        " del pedido de venta.",
    )

    mrw_retorno = fields.Selection(
        selection=[
            ("N", "Sin retorno"),
            ("D", "Retorno de albarán cobro en destino"),
            ("S", "Retorno de mercancia"),
        ],
        default="N",
    )

    mrw_api_language = fields.Char(
        string="Language Code",
        default="3082",
        help="3082 for Spanish; 2070 for Portuguese",
    )
    mrw_api_filter_type = fields.Integer(
        string="Filter Type",
        default=0,
        help="0 for tracking number; 1 for reference; 2 package reference",
    )
    mrw_api_information_type = fields.Integer(
        string="Information Type",
        default=0,
        help="0 for Basic Information; 1 for Detailed",
    )

    @api.constrains("mrw_en_franquicia")
    def check_mrw_en_franquicia(self):
        for record in self:
            if record.mrw_en_franquicia in ("R", "A"):
                raise UserError(
                    self.env._(
                        "For the moment MRW only supports:\n"
                        "- Sin recogida ni entrega en franquicia.\n"
                        "- Con entrega en franquicia. "
                    )
                )

    @api.model
    def _mrw_log_request(self, mrw_request):
        """Log the last raw SOAP request/response to ir.logging if debug is
        active in the carrier. Request and response are logged independently
        so a missing response (e.g. transport error) still logs the request."""
        if not self.debug_logging:
            return
        for direction in ("last_sent", "last_received"):
            # Don't fail hard on this. Sometimes zeep could not be able to
            # keep history
            try:
                entry = getattr(mrw_request.history, direction)
                # decode: log_xml stores it in a text column, and psycopg2
                # can't adapt bytes (the error is silently swallowed there)
                envelope = etree.tostring(
                    entry["envelope"], encoding="UTF-8", pretty_print=True
                ).decode("utf-8")
            except Exception:
                continue
            func = "mrw_request" if direction == "last_sent" else "mrw_response"
            self.log_xml(envelope, func)

    def _mrw_check_response(self, response):
        if not int(response["Estado"]):
            raise UserError(self.env._("MRW Error: %s", response["Mensaje"]))
        elif response["Estado"] and response["Mensaje"]:
            return response["Mensaje"]
        return ""

    # Leading street-type words normalized to the abbreviation MRW expects
    MRW_STREET_TYPES = {
        "calle": "C/",
        "carrer": "C/",
        "avenida": "Avda.",
        "avinguda": "Avda.",
        "avda": "Avda.",
        "plaza": "Pza.",
        "plaça": "Pza.",
        "pza": "Pza.",
        "paseo": "Pº",
        "passeig": "Pº",
        "carretera": "Ctra.",
        "ctra": "Ctra.",
    }

    # A standalone house number: not part of a floor/door pattern like
    # "3º", "3ª" or "4-1", and not preceded by other digits or a dash.
    MRW_NUMBER_RE = r"(?!(\d+[ºª]?-))(?!(\d+[ºª]))(?<![-\d])\d+"

    def _mrw_find_number(self, street, allow_range=False):
        number = re.search(self.MRW_NUMBER_RE, street) or re.search(
            r"S\/N|s\/n", street
        )
        if not number and allow_range:
            # "36-38" style range: MRW only accepts digits, send the first one
            number = re.search(r"(?<![-\d])(\d+)-\d+", street)
        return number

    def _mrw_zip(self, partner):
        zip_code = (partner.zip or "").strip().upper()
        if partner.country_id.code == "AD":
            # MRW ships to Andorra on the national network. It does not know
            # the "AD500" codes: it wants the digits with a "00" prefix.
            match = re.fullmatch(r"AD\s*-?\s*(\d{3})", zip_code)
            if match:
                zip_code = "00" + match[1]
        return zip_code

    def mrw_address(self, partner, international):
        # Method to get parameters CodigoTipoVia, Via, Numero, Resto from odoo
        # address. The street is split at the house number: what comes before
        # is the Via, the digits are the Numero (MRW rejects non-numeric
        # characters there) and everything after (stair/floor/door, letter
        # suffixes like "48a") goes to Resto together with street2.

        street = (partner.street or "").strip()
        street2 = (partner.street2 or "").strip()
        if not street:
            raise UserError(self.env._("Couldn't find partner %s street", partner.name))
        if international:
            return {
                "Via": " ".join(part for part in (street, street2) if part),
                "CodigoPostal": partner.zip or "",
                "Poblacion": partner.city or "",
                "Estado": partner.state_id.name or "",
                "CodigoPais": partner.country_id.code or "",
            }
        via = street
        numero = ""
        resto = street2
        number = self._mrw_find_number(street, allow_range=True)
        if number:
            numero = (
                "0"
                if number[0] in ("S/N", "s/n")
                else re.match(r"\d+", number[0])[0]
            )
            via = street[: number.start()].strip(" ,")
            after = street[number.end() :].strip(" ,")
            if not via:
                # American style ("548 Market street"): the number comes
                # first and the street name after it
                via = after
                resto = street2
            else:
                resto = " ".join(part for part in (after, street2) if part)
        else:
            number2 = self._mrw_find_number(street2)
            if number2:
                numero = "0" if number2[0] in ("S/N", "s/n") else number2[0]
                resto = " ".join(
                    part
                    for part in (
                        street2[: number2.start()].strip(" ,"),
                        street2[number2.end() :].strip(" ,"),
                    )
                    if part
                )
        street_type = ""
        prefix = re.match(r"[a-zA-Z]{1,4}[\/\.]", via)
        if prefix:
            street_type = prefix[0]
            via = via[prefix.end() :]
        else:
            word = re.match(r"([^\W\d_]+)\s+", via, re.UNICODE)
            if word and word[1].lower() in self.MRW_STREET_TYPES:
                street_type = self.MRW_STREET_TYPES[word[1].lower()]
                via = via[word.end() :]

        return {
            "CodigoTipoVia": street_type,
            "Via": via.strip(" ,"),
            "Numero": numero,
            "Resto": resto.strip(" ,"),
            "CodigoPostal": self._mrw_zip(partner),
            "Poblacion": partner.city or "",
        }

    def get_notifications(self, partner):
        notifications = {}
        channel = self.mrw_notification_channel
        if channel:
            notifications["NotificacionRequest"] = {}
            notifications["NotificacionRequest"]["CanalNotificacion"] = channel
            notifications["NotificacionRequest"]["TipoNotificacion"] = (
                self.mrw_notification_type
            )
            notifications["NotificacionRequest"]["MailSMS"] = (
                partner.email if channel == "1" else partner.phone
            )
        return notifications

    def _prepare_mrw_shipping(self, picking):
        """Convert picking values for mrw api
        :param picking record with picking to send
        :returns dict values for the connector
        """
        self.ensure_one()
        receiving_partner = picking.partner_id
        today = datetime.today()
        vals = {
            # Nodo opcional que contendrá información sobre los datos de recogida u
            # origen del envío solicitado.
            # De momento no esta implementada la funcionalidad, así que se le pasen
            # datos o no, siempre se cogerá la información del abonado.
            "DatosRecogida": "",
            "DatosEntrega": {
                "Direccion": self.mrw_address(
                    receiving_partner, self.international_shipping
                ),
                "Nif": receiving_partner.vat or "",
                "Nombre": receiving_partner.name,
                "Telefono": receiving_partner.phone or "",
                "ALaAtencionDe": "",
                "Observaciones": html2plaintext(picking.note) or "",
            },
            # nodo opcional
            "DatosServicio": {
                "Fecha": today,
                # número opcional de referencia del envío del cliente
                "Referencia": picking.name,
                "CodigoServicio": self.mrw_service,
                "Bultos": "",
                "NumeroBultos": picking.number_of_packages or 1,
                "Peso": str(picking.shipping_weight).replace(".", ","),
                "Notificaciones": self.get_notifications(receiving_partner),
                # Hay más campos no obligatorios no puestos aqui
            },
        }

        if not self.international_shipping:
            # Campos específicos de envío nacional en DatosEntrega
            vals["DatosEntrega"]["Contacto"] = ""
            # Lista opcional de rangos horarios. Contendrá una lista de nodos con
            # los siguientes elementos:
            #  -Desde: Rango inferior del horario en formato HH:MM
            #  -Hasta: Rango superior del horario en formato HH:MM
            if self.mrw_horario_from == 0.0 and self.mrw_horario_to == 23.99:
                horario = []
            else:
                horario = {
                    "Rangos": {
                        "HorarioRangoRequest": {
                            "Desde": str(self.mrw_horario_from),
                            "Hasta": str(self.mrw_horario_to),
                        }
                    }
                }
            vals["DatosEntrega"]["Horario"] = horario

            # Campos específicos de envío nacional en DatosServicio
            # Indicador de recogida/entrega en franquicia. De momento la única
            # que esta implementada es la entrega en franquicia.
            vals["DatosServicio"]["EnFranquicia"] = self.mrw_en_franquicia
            # En caso de servicio URGENTE HOY (o URGENTE HOY EXPEDICIÓN) hay
            # que indicar en que frecuencia saldrá el servicio. Valores
            # posibles: Frecuencia 1, Frecuencia 2
            vals["DatosServicio"]["Frecuencia"] = (
                "Frecuencia 1" if self.mrw_service in ("0005", "0006") else ""
            )
            # Número sobre para servicios prepagados.
            vals["DatosServicio"]["NumeroSobre"] = ""
            vals["DatosServicio"]["Reembolso"] = self.mrw_reembolso
            vals["DatosServicio"]["ImporteReembolso"] = (
                str(picking.sale_id.amount_total).replace(".", ",")
                if self.mrw_reembolso != "N"
                else ""
            )
            vals["DatosServicio"]["Retorno"] = self.mrw_retorno
        else:
            # Codigo de moneda asociado a ValorEstadistico
            vals["DatosServicio"]["CodigoMoneda"] = ""
            # Valor estadístico del envío interpretado con la moneda indicada
            # en CodigoMoneda.
            vals["DatosServicio"]["ValorEstadistico"] = ""
            vals["DatosServicio"]["ValorEstadisticoEuros"] = ""
        return vals

    def mrw_send_shipping(self, pickings):
        return [self.mrw_create_shipping(p) for p in pickings]

    def mrw_create_shipping(self, picking):
        """Send the package to mrw
        :param picking: A recordset of pickings
        :return list: A list of dictionaries although in practice it's
        called one by one and only the first item in the dict is taken. Due
        to this design, we have to inject vals in the context to be able to
        add them to the message.
        """
        mrw_request = MRWRequest(self)
        vals = self._prepare_mrw_shipping(picking)
        response = mrw_request._send_shipping(vals)
        vals.update({"tracking_number": False, "exact_price": 0})
        response_message = self._mrw_check_response(response)
        mrw_tracking_ref = response["NumeroEnvio"]
        vals["tracking_number"] = mrw_tracking_ref or ""
        label = self.mrw_get_label(mrw_tracking_ref, picking)
        # We post an extra message in the chatter with the barcode and the
        # label because there's clean way to override the one sent by core.
        body = "{}<br>{}".format(
            response_message or "",
            self.env._("MRW Shipping Label:"),
        )
        attachment = []
        if label and "EtiquetaFile" in label and label["EtiquetaFile"]:
            attachment = [
                (
                    f"mrw_label_{mrw_tracking_ref}.pdf",
                    label["EtiquetaFile"],
                )
            ]
        picking.message_post(body=body, attachments=attachment)
        return vals

    def mrw_rate_shipment(self, order):
        """There's no public API so another price method should be used."""
        return {
            "success": True,
            "price": self.product_id.lst_price,
            "error_message": self.env._(
                "MRW API doesn't provide methods to compute delivery rates so you"
                " should rely on another price method instead or override this one in"
                " your custom code.\n"
                " Zero price can also be set in order to invoice it later to the"
                " customer: check the field 'Free if order amount is above' and put"
                " Import=0."
            ),
            "warning_message": self.env._(
                "MRW API doesn't provide methods to compute delivery rates so you"
                " should rely on another price method instead or override this one in"
                " your custom code.\n"
                " Zero price can also be set in order to invoice it later to the"
                " customer: check the field 'Free if order amount is above' and put"
                " Import=0."
            ),
        }

    def mrw_cancel_shipment(self, pickings):
        """ "Cancel the expedition
        :param pickings - stock.picking recordset
        :returns tracking_number of shippig cancelled
        """

        for picking in pickings.filtered("carrier_tracking_ref"):
            mrw_request = MRWRequest(self)
            response = mrw_request._cancel_shipment(picking.carrier_tracking_ref)
            self._mrw_check_response(response)
        return True

    def _prepare_label(self, mrw_tracking_ref):
        return {
            "NumeroEnvio": mrw_tracking_ref,
            "ReportTopMargin": self.mrw_label_top_margin,
            "ReportLeftMargin": self.mrw_label_left_margin,
        }

    def mrw_get_label(self, mrw_tracking_ref, picking):
        """Generate label for picking
        :param picking - stock.picking record
        :returns pdf file
        """
        self.ensure_one()
        if not mrw_tracking_ref:
            return False
        vals = self._prepare_label(mrw_tracking_ref)
        mrw_request = MRWRequest(self)
        label = mrw_request._get_label(vals)
        self._mrw_check_response(label)
        return label

    def mrw_get_tracking_link(self, picking):
        """Provide tracking link for the customer"""
        tracking_url = (
            "https://www.mrw.es/seguimiento_envios/MRW_resultados_consultas.asp?"
            "modo={}&envio={}"
        )
        modo = "internacional" if self.international_shipping else "nacional"
        return tracking_url.format(modo, picking.carrier_tracking_ref)

    def action_get_manifest(self):
        """Action to launch the manifest wizard"""
        self.ensure_one()
        wizard = self.env["mrw.manifest.wizard"].create({"carrier_id": self.id})
        view_id = self.env.ref("delivery_mrw.delivery_mrw_manifest_wizard_form").id
        return {
            "name": self.env._("MRW Manifest"),
            "type": "ir.actions.act_window",
            "view_mode": "form",
            "res_model": "mrw.manifest.wizard",
            "view_id": view_id,
            "views": [(view_id, "form")],
            "target": "new",
            "res_id": wizard.id,
            "context": self.env.context,
        }

    def _prepare_mrw_tracking(self, picking):
        self.ensure_one()
        return {
            "login": self.mrw_username,
            "pass": self.mrw_password,
            "codigoIdioma": self.mrw_api_language,
            "tipoFiltro": self.mrw_api_filter_type,
            "valorFiltroDesde": picking.carrier_tracking_ref,
            "valorFiltroHasta": picking.carrier_tracking_ref,
            "fechaDesde": "",
            "fechaHasta": "",
            "tipoInformacion": self.mrw_api_information_type,
            "codigoAbonado": self.mrw_client_code,
            "codigoFranquicia": self.mrw_franquicia_code,
        }

    def mrw_tracking_state_update(self, picking):
        """Tracking state update"""
        self.ensure_one()
        if not picking.carrier_tracking_ref:
            return
        mrw_request = MRWRequest(self)
        vals = self._prepare_mrw_tracking(picking)
        response = mrw_request._get_tracking_states(vals)
        if response["MensajeSeguimiento"] != "Busqueda correcta por Número de Albarán.":
            raise UserError(self.env._(response["MensajeSeguimiento"]))
        tracking_states = mrw_request._process_mrw_tracking_response(response)
        if not tracking_states:
            return
        date_format = "%d/%m/%Y %H:%M"
        tracking_lines = []
        for t in tracking_states:
            date_str = t.get("delivery_date").strftime(date_format)
            tracking_lines.append(
                f"{date_str} - [{t.get('state_code')}] {t.get('description')}"
            )
        picking.tracking_state_history = "\n".join(tracking_lines)
        tracking = tracking_states.pop()
        state_code = tracking.get("state_code")
        picking.tracking_state = "[{}] {}".format(
            state_code, tracking.get("description")
        )
        delivery_state = MRW_TRACKING_STATES_MAP.get(state_code, "in_transit")
        picking.delivery_state = delivery_state
        if delivery_state == "customer_delivered":
            # The tracking dates are Madrid time (shown as is in the history
            # above); Odoo stores datetimes as naive UTC.
            delivered = (
                tracking.get("delivery_date")
                .replace(tzinfo=MRW_TZ)
                .astimezone(timezone.utc)
                .replace(tzinfo=None)
            )
            picking.write({"date_delivered": delivered})
