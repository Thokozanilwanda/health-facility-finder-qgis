# -*- coding: utf-8 -*-

import os
import json
import psycopg2

from contextlib import closing

from qgis.PyQt.QtCore import (
    Qt,
    QVariant,
    QUrl,
    QTimer,
    QLocale,
    QTranslator,
    QCoreApplication
)

from qgis.PyQt.QtGui import QIcon

from qgis.PyQt.QtWidgets import (
    QAction,
    QLabel,
    QTableWidgetItem,
    QAbstractItemView
)

from qgis.PyQt.QtNetwork import (
    QNetworkRequest,
    QNetworkReply
)

from qgis.gui import QgsMapToolEmitPoint

from qgis.core import (
    QgsSettings,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsProject,
    QgsVectorLayer,
    QgsPointXY,
    QgsFeature,
    QgsGeometry,
    QgsField,
    QgsMarkerSymbol,
    QgsLineSymbol,
    QgsRectangle,
    QgsNetworkAccessManager
)

from .health_facility_finder_dialog import HealthFacilityFindeRDialog


# =============================================
# DATABASE CONNECTION
# =============================================

DB = dict(
    dbname="health_gis",
    user="postgres",
    password="1234567890",
    host="localhost",
    port="5432"
)


# =============================================
# MAIN PLUGIN CLASS
# =============================================

class HealthFacilityFindeR:

    def __init__(self, iface):

        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)

        self.actions = []
        self.menu = "&Health Facility Finder"
        self.first_start = True

        self.origin = None
        self.rows = []
        self.layer_ids = {}

        self.route_reply = None
        self.pending_route = None
        self.previous_tool = None

        self.dlg = None

        locale = QgsSettings().value(
            'locale/userLocale',
            QLocale().name()
        )[0:2]

        locale_path = os.path.join(
            self.plugin_dir,
            'i18n',
            '{}.qm'.format(locale)
        )

        if os.path.exists(locale_path):
            self.translator = QTranslator()
            self.translator.load(locale_path)
            QCoreApplication.installTranslator(
                self.translator
            )


    # =========================================
    # TRANSLATION
    # =========================================

    def tr(self, message):

        return QCoreApplication.translate(
            'HealthFacilityFindeR',
            message
        )


    # =========================================
    # PLUGIN TOOLBAR AND MENU
    # =========================================

    def initGui(self):

        icon_path = os.path.join(
            self.plugin_dir,
            'icon.png'
        )

        action = QAction(
            QIcon(icon_path),
            "Health Facility Finder",
            self.iface.mainWindow()
        )

        action.triggered.connect(self.run)

        self.iface.addToolBarIcon(action)

        self.iface.addPluginToMenu(
            self.menu,
            action
        )

        self.actions.append(action)


    # =========================================
    # UNLOAD PLUGIN
    # =========================================

    def unload(self):

        if self.dlg is not None:

            self.cancel_route()

            if self.canvas.mapTool() == self.tool:
                self.canvas.unsetMapTool(self.tool)

            for key in list(self.layer_ids):
                self.remove_output(key)

            self.dlg.close()
            self.dlg.deleteLater()

        for action in self.actions:

            self.iface.removePluginMenu(
                self.menu,
                action
            )

            self.iface.removeToolBarIcon(action)

        if hasattr(self, 'translator'):
            QCoreApplication.removeTranslator(
                self.translator
            )


    # =========================================
    # OPEN PLUGIN DIALOG
    # =========================================

    def run(self):

        if self.first_start:

            self.first_start = False

            self.dlg = HealthFacilityFindeRDialog()

            self.dlg.setModal(False)

            self.canvas = self.iface.mapCanvas()

            self.tool = QgsMapToolEmitPoint(
                self.canvas
            )

            self.tool.canvasClicked.connect(
                self.on_map_click
            )

            self.dlg.btnPick.clicked.connect(
                self.start_pick
            )

            # Routing timer
            self.route_timer = QTimer(self.dlg)

            self.route_timer.setSingleShot(True)

            self.route_timer.timeout.connect(
                self.request_route
            )

            # Configure results table
            table = self.dlg.tblResults

            table.setColumnCount(3)

            table.setHorizontalHeaderLabels([
                "Name",
                "Type",
                "Distance (m)"
            ])

            table.setSelectionBehavior(
                QAbstractItemView.SelectRows
            )

            table.setSelectionMode(
                QAbstractItemView.SingleSelection
            )

            table.setEditTriggers(
                QAbstractItemView.NoEditTriggers
            )

            table.setSortingEnabled(False)

            # Make facility rows clickable
            table.cellClicked.connect(
                self.on_facility_clicked
            )

            # Replace results input with a label
            self.setup_results_count()

        self.dlg.show()
        self.dlg.raise_()


    def setup_results_count(self):
        from qgis.PyQt.QtWidgets import QLabel, QBoxLayout

        self.count_label = self.dlg.findChild(
            QLabel, "lblResultsCount"
        )

        old_spin = getattr(self.dlg, "spinN", None)

        if old_spin is not None:
            old_spin.hide()

        for label in self.dlg.findChildren(QLabel):
            if label.text().strip().lower().rstrip(":") == "number of results":
                label.hide()

        if self.count_label is None:
            table = self.dlg.tblResults
            parent = table.parentWidget()

            self.count_label = QLabel("Facilities found: 0", parent)
            self.count_label.setObjectName("lblResultsCount")

            layout = parent.layout()

            if isinstance(layout, QBoxLayout):
                index = layout.indexOf(table)

                if index >= 0:
                    layout.insertWidget(index, self.count_label)
                else:
                    layout.addWidget(self.count_label)

            elif layout is not None:
                layout.addWidget(self.count_label)

            else:
                rect = table.geometry()

                self.count_label.setGeometry(
                    rect.x(), rect.y(), rect.width(), 25
                )

                table.setGeometry(
                    rect.x(),
                    rect.y() + 28,
                    rect.width(),
                    max(1, rect.height() - 28)
                )

        self.count_label.setStyleSheet(
            "color: green; font-size: 14px; font-weight: bold;"
        )

        self.count_label.setText("Facilities found: 0")
        self.count_label.show()

    def start_pick(self):

        self.previous_tool = self.canvas.mapTool()

        self.canvas.setMapTool(self.tool)

        self.dlg.hide()

        self.iface.messageBar().pushInfo(
            "Health Facility Finder",
            "Click your starting location on the map."
        )


    # =========================================
    # CAPTURE MAP COORDINATES
    # =========================================

    def on_map_click(self, point, button):

        if button != Qt.LeftButton:
            return

        src = (
            self.canvas
            .mapSettings()
            .destinationCrs()
        )

        dst = QgsCoordinateReferenceSystem(
            "EPSG:4326"
        )

        transform = QgsCoordinateTransform(
            src,
            dst,
            QgsProject.instance()
        )

        p = transform.transform(point)

        if (
            self.previous_tool is not None
            and self.previous_tool != self.tool
        ):

            self.canvas.setMapTool(
                self.previous_tool
            )

        else:

            self.canvas.unsetMapTool(self.tool)

        self.dlg.show()
        self.dlg.raise_()

        self.search(p.x(), p.y())


    # =========================================
    # SEARCH ALL FACILITIES WITHIN DISTANCE
    # =========================================

    def search(self, lng, lat):

        self.cancel_route()

        # Remove previous search results
        for key in (
            "route",
            "destination",
            "origin",
            "results"
        ):

            self.remove_output(key)

        # Save the original selected location
        self.origin = QgsPointXY(lng, lat)

        self.rows = []

        table = self.dlg.tblResults

        table.setRowCount(0)

        self.count_label.setText("0")

        # Display starting location
        self.add_marker(
            "origin",
            "Selected Starting Location",
            self.origin,
            "#198754"
        )

        max_km = self.dlg.spinDist.value()

        max_m = max_km * 1000

        # No LIMIT.
        # Retrieve all facilities within distance.
        sql = """
            SELECT
                facility_id AS id,
                facility_name AS name,
                'Unknown' AS type,

                ST_Distance(
                    geom::geography,
                    ST_SetSRID(
                        ST_MakePoint(%s, %s),
                        4326
                    )::geography
                ) AS distance_m,

                ST_X(geom) AS longitude,
                ST_Y(geom) AS latitude

            FROM public.malawi_health_facilities

            WHERE ST_DWithin(
                geom::geography,
                ST_SetSRID(
                    ST_MakePoint(%s, %s),
                    4326
                )::geography,
                %s
            )

            ORDER BY distance_m, facility_id;
        """

        try:

            with closing(
                psycopg2.connect(**DB)
            ) as conn:

                with conn.cursor() as cur:

                    cur.execute(
                        sql,
                        (
                            lng,
                            lat,
                            lng,
                            lat,
                            max_m
                        )
                    )

                    self.rows = cur.fetchall()

        except Exception as e:

            self.count_label.setText(
                "Search failed"
            )

            self.iface.messageBar().pushCritical(
                "Health Facility Finder",
                "Database error: " + str(e)
            )

            return

        # Populate results table
        table.setRowCount(len(self.rows))

        for i, row in enumerate(self.rows):

            fid, name, ftype, dist, x, y = row

            table.setItem(
                i,
                0,
                QTableWidgetItem(
                    str(name or "Unnamed facility")
                )
            )

            table.setItem(
                i,
                1,
                QTableWidgetItem(str(ftype))
            )

            table.setItem(
                i,
                2,
                QTableWidgetItem(
                    str(round(dist))
                )
            )

        table.resizeColumnsToContents()

        # Automatically display number found
        count = len(self.rows)

        self.count_label.setText(str(count))

        # Display results on map
        self.add_result_layer()

        # Keep starting location above results
        self.add_marker(
            "origin",
            "Selected Starting Location",
            self.origin,
            "#198754"
        )

        if count == 0:

            self.iface.messageBar().pushWarning(
                "Health Facility Finder",
                "No health facilities found within "
                f"{max_km:g} km."
            )

        else:

            self.iface.messageBar().pushSuccess(
                "Health Facility Finder",
                f"{count} health facilities found "
                f"within {max_km:g} km."
            )


    # =========================================
    # REMOVE PREVIOUS OUTPUT LAYER
    # =========================================

    def remove_output(self, key):

        layer_id = self.layer_ids.pop(
            key,
            None
        )

        if layer_id:

            project = QgsProject.instance()

            if project.mapLayer(layer_id):

                project.removeMapLayer(layer_id)


    # =========================================
    # REGISTER OUTPUT LAYER
    # =========================================

    def register_output(self, key, layer):

        self.remove_output(key)

        QgsProject.instance().addMapLayer(layer)

        self.layer_ids[key] = layer.id()


    # =========================================
    # DISPLAY FACILITIES ON MAP
    # =========================================

    def add_result_layer(self):

        if not self.rows:
            return

        layer = QgsVectorLayer(
            "Point?crs=EPSG:4326",
            "Nearest Health Facilities",
            "memory"
        )

        provider = layer.dataProvider()

        provider.addAttributes([

            QgsField(
                "id",
                QVariant.String
            ),

            QgsField(
                "name",
                QVariant.String
            ),

            QgsField(
                "type",
                QVariant.String
            ),

            QgsField(
                "distance_m",
                QVariant.Double
            )

        ])

        layer.updateFields()

        features = []

        for row in self.rows:

            fid, name, ftype, dist, lng, lat = row

            feature = QgsFeature(
                layer.fields()
            )

            point = QgsPointXY(
                float(lng),
                float(lat)
            )

            feature.setGeometry(
                QgsGeometry.fromPointXY(point)
            )

            feature.setAttributes([

                str(fid),

                str(name or "Unnamed facility"),

                str(ftype),

                float(dist)

            ])

            features.append(feature)

        provider.addFeatures(features)

        layer.updateExtents()

        symbol = QgsMarkerSymbol.createSimple({

            "name": "circle",

            "color": "#f59e0b",

            "outline_color": "#ffffff",

            "outline_width": "0.4",

            "size": "4"

        })

        layer.renderer().setSymbol(symbol)

        self.register_output(
            "results",
            layer
        )


    # =========================================
    # DISPLAY LOCATION MARKER
    # =========================================

    def add_marker(
        self,
        key,
        name,
        point,
        color
    ):

        layer = QgsVectorLayer(
            "Point?crs=EPSG:4326",
            name,
            "memory"
        )

        provider = layer.dataProvider()

        feature = QgsFeature()

        feature.setGeometry(
            QgsGeometry.fromPointXY(point)
        )

        provider.addFeatures([feature])

        layer.updateExtents()

        symbol = QgsMarkerSymbol.createSimple({

            "name": "circle",

            "color": color,

            "outline_color": "#ffffff",

            "outline_width": "0.5",

            "size": "6"

        })

        layer.renderer().setSymbol(symbol)

        self.register_output(key, layer)

        self.canvas.refresh()


    # =========================================
    # WHEN USER CLICKS A FACILITY
    # =========================================

    def on_facility_clicked(
        self,
        row,
        column
    ):

        if self.origin is None:
            return

        if row < 0 or row >= len(self.rows):
            return

        # Cancel previous routing request
        self.cancel_route()

        # Remove previous route and destination
        self.remove_output("route")
        self.remove_output("destination")

        fid, name, ftype, dist, lng, lat = (
            self.rows[row]
        )

        name = str(
            name or "Unnamed facility"
        )

        destination = QgsPointXY(
            float(lng),
            float(lat)
        )

        # Display selected facility in red
        self.add_marker(
            "destination",
            "Selected Facility - " + name,
            destination,
            "#dc2626"
        )

        # Zoom to starting point and facility
        self.zoom_to_points([
            self.origin,
            destination
        ])

        # Save route request
        self.pending_route = (
            self.origin,
            destination,
            name
        )

        self.iface.messageBar().pushInfo(
            "Health Facility Finder",
            "Calculating route to " + name
        )

        # Request route after a short delay
        self.route_timer.start(1000)


    # =========================================
    # CANCEL PREVIOUS ROUTE
    # =========================================

    def cancel_route(self):

        if hasattr(self, "route_timer"):

            self.route_timer.stop()

        self.pending_route = None

        reply = self.route_reply

        self.route_reply = None

        if reply is not None:

            reply.abort()


    # =========================================
    # REQUEST ROAD ROUTE USING OSRM
    # =========================================

    def request_route(self):

        if self.pending_route is None:
            return

        origin, destination, name = (
            self.pending_route
        )

        self.pending_route = None

        url = (

            "https://router.project-osrm.org"
            "/route/v1/driving/"

            f"{origin.x():.7f},"
            f"{origin.y():.7f};"

            f"{destination.x():.7f},"
            f"{destination.y():.7f}"

            "?overview=full"
            "&geometries=geojson"
            "&steps=false"

        )

        request = QNetworkRequest(
            QUrl(url)
        )

        request.setRawHeader(
            b"User-Agent",
            b"HealthFacilityFinder-QGIS/1.0"
        )

        if hasattr(
            request,
            "setTransferTimeout"
        ):

            request.setTransferTimeout(15000)

        manager = QgsNetworkAccessManager.instance()

        reply = manager.get(request)

        self.route_reply = reply

        reply.finished.connect(

            lambda: self.route_finished(
                reply,
                origin,
                destination,
                name
            )

        )


    # =========================================
    # PROCESS RETURNED ROAD ROUTE
    # =========================================

    def route_finished(
        self,
        reply,
        origin,
        destination,
        name
    ):

        try:

            # Ignore outdated route requests
            if reply is not self.route_reply:
                return

            self.route_reply = None

            if reply.error() != QNetworkReply.NoError:

                raise RuntimeError(
                    reply.errorString()
                )

            response = bytes(
                reply.readAll()
            ).decode("utf-8")

            data = json.loads(response)

            if (
                data.get("code") != "Ok"
                or not data.get("routes")
            ):

                raise RuntimeError(
                    data.get(
                        "message",
                        "No road route found."
                    )
                )

            route = data["routes"][0]

            coordinates = (
                route["geometry"]["coordinates"]
            )

            points = [

                QgsPointXY(
                    float(coord[0]),
                    float(coord[1])
                )

                for coord in coordinates

            ]

            if len(points) < 2:

                raise RuntimeError(
                    "Invalid route geometry."
                )

            distance_km = (
                float(route["distance"]) / 1000
            )

            duration_minutes = (
                float(route["duration"]) / 60
            )

            self.draw_route(
                points,
                name,
                distance_km,
                duration_minutes
            )

            # Zoom to entire road route
            self.zoom_to_points(
                [origin, destination] + points
            )

            self.iface.messageBar().pushSuccess(

                "Health Facility Finder",

                f"Route to {name} | "
                f"Road distance: {distance_km:.2f} km | "
                f"Estimated driving time: "
                f"{duration_minutes:.0f} minutes"

            )

        except Exception as e:

            self.iface.messageBar().pushWarning(

                "Health Facility Finder",

                "Road route unavailable: "
                + str(e)

            )

        finally:

            reply.deleteLater()


    # =========================================
    # DRAW ROAD ROUTE ON MAP
    # =========================================

    def draw_route(
        self,
        points,
        name,
        distance_km,
        duration_minutes
    ):

        self.remove_output("route")

        layer = QgsVectorLayer(

            "LineString?crs=EPSG:4326",

            "Route to " + name,

            "memory"

        )

        provider = layer.dataProvider()

        provider.addAttributes([

            QgsField(
                "facility",
                QVariant.String
            ),

            QgsField(
                "road_km",
                QVariant.Double
            ),

            QgsField(
                "minutes",
                QVariant.Double
            )

        ])

        layer.updateFields()

        feature = QgsFeature(
            layer.fields()
        )

        geometry = QgsGeometry.fromPolylineXY(
            points
        )

        feature.setGeometry(geometry)

        feature.setAttributes([

            name,

            round(distance_km, 2),

            round(duration_minutes, 1)

        ])

        success, features = provider.addFeatures(
            [feature]
        )

        if not success:

            raise RuntimeError(
                "Failed to create route layer."
            )

        layer.updateExtents()

        # Blue route line
        symbol = QgsLineSymbol.createSimple({

            "line_color": "#2563eb",

            "line_width": "1.2",

            "line_style": "solid",

            "capstyle": "round",

            "joinstyle": "round"

        })

        layer.renderer().setSymbol(symbol)

        self.register_output(
            "route",
            layer
        )

        # Move markers above route layer
        root = QgsProject.instance().layerTreeRoot()

        for key in ("origin", "destination"):

            layer_id = self.layer_ids.get(key)

            if layer_id:

                node = root.findLayer(layer_id)

                if node is not None:

                    parent = node.parent()

                    clone = node.clone()

                    parent.removeChildNode(node)

                    root.insertChildNode(0, clone)

        self.canvas.refresh()


    # =========================================
    # AUTOMATIC MAP ZOOM
    # =========================================

    def zoom_to_points(self, points):

        if not points:
            return

        xs = [point.x() for point in points]

        ys = [point.y() for point in points]

        xmin = min(xs)
        xmax = max(xs)

        ymin = min(ys)
        ymax = max(ys)

        x_padding = max(
            (xmax - xmin) * 0.15,
            0.002
        )

        y_padding = max(
            (ymax - ymin) * 0.15,
            0.002
        )

        extent = QgsRectangle(

            xmin - x_padding,

            ymin - y_padding,

            xmax + x_padding,

            ymax + y_padding

        )

        source_crs = QgsCoordinateReferenceSystem(
            "EPSG:4326"
        )

        destination_crs = (
            self.canvas
            .mapSettings()
            .destinationCrs()
        )

        transform = QgsCoordinateTransform(

            source_crs,

            destination_crs,

            QgsProject.instance()

        )

        transformed_extent = (
            transform.transformBoundingBox(extent)
        )

        self.canvas.setExtent(
            transformed_extent
        )

        self.canvas.refresh()
