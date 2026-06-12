import os
import tempfile
import math
from qgis.core import (
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingParameterRasterLayer,
    QgsProcessingParameterVectorLayer,
    QgsProcessingParameterNumber,
    QgsProcessingException,
    QgsVectorLayer,
    QgsRasterLayer,
    QgsField
)
from PyQt5.QtCore import QVariant
import processing

# Configuramos Matplotlib para que genere imágenes en segundo plano sin congelar QGIS
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

class DelimitarCuencas(QgsProcessingAlgorithm):
    
    INPUT_DEM = 'INPUT_DEM'
    INPUT_POUR_PTS = 'INPUT_POUR_PTS'
    STREAM_THRESHOLD = 'STREAM_THRESHOLD'
    SNAP_DIST = 'SNAP_DIST'

    def name(self):
        return 'delimitarcuencas_tesis'

    def displayName(self):
        return 'Delimitación de Cuencas (Tabla + Perfiles Individuales)'

    def group(self):
        return 'Mis Herramientas'

    def groupId(self):
        return 'misherramientas'

    def shortDescription(self):
        return "Automatiza la delimitación de cuencas hidrográficas y cálculo de índices morfométricos."

    def shortHelpString(self):
        return """
        <html>
        <body>
        <h2>Guía de Usuario: Delimitación de Cuencas</h2>
        <p>Esta herramienta automatiza el flujo de trabajo hidrológico completo dentro de QGIS. A partir de un Modelo de Elevación Digital (DEM), el algoritmo ejecuta la corrección topográfica (relleno de sumideros), calcula la dirección y acumulación de flujo, y extrae la red de drenaje. Su propósito principal es delimitar cuencas hidrográficas de forma masiva, calculando automáticamente sus índices morfométricos clave y generando gráficos listos para informes del perfil longitudinal de cada cauce principal.</p>

        <h3>Requisitos Previos</h3>
        <ul>
            <li><b>Plugin necesario:</b> El motor de procesamiento WhiteboxTools debe estar instalado y correctamente enlazado en la configuración de Proveedores de Procesos de QGIS.</li>
            <li><b>Proyección de datos:</b> Es estrictamente obligatorio que tanto el DEM como la capa de puntos exutorios se encuentren en un Sistema de Referencia de Coordenadas (SRC) proyectado (métrico, como UTM). Si se ingresan datos en coordenadas geográficas (grados decimales), la herramienta detendrá su ejecución por seguridad topográfica.</li>
        </ul>

        <h3>Parámetros de entrada</h3>
        <ul>
            <li><b>DEM:</b> Capa ráster base que representa la topografía continua del terreno.</li>
            <li><b>Puntos Exutorios:</b> Capa vectorial de puntos que define las salidas o desembocaduras de las cuencas a delimitar.</li>
            <li><b>Umbral (Threshold):</b> Define la cantidad de píxeles necesarios para iniciar un cauce. Recomendado: 500 - 1000.</li>
            <li><b>Snap distance:</b> Radio de búsqueda en metros para reubicar los puntos al cauce más cercano. Recomendado: 100 - 300 metros.</li>
        </ul>

        <h3>Salidas (Se guardan junto al DEM)</h3>
        <ul>
            <li><b>Vector_streams.shp:</b> Red de drenaje extraída.</li>
            <li><b>Longest_flowpath.shp:</b> Flujo de agua más largo dentro de cada cuenca.</li>
            <li><b>Watershed_polig.shp:</b> Cuencas delimitadas. Su tabla incluye: Área (km²), Perímetro (km), Longitud del cauce (km), Cotas Máxima/Mínima (m s.n.m.), Índices Kc, Rr y Dd.</li>
            <li><b>Perfil_Topografico.png:</b> Gráficos individuales del perfil de elevación longitudinal.</li>
        </ul>
        </body>
        </html>
        """

    def createInstance(self):
        return DelimitarCuencas()

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterRasterLayer(self.INPUT_DEM, 'Modelo de Elevación Digital (DEM)'))
        self.addParameter(QgsProcessingParameterVectorLayer(self.INPUT_POUR_PTS, 'Puntos Exutorios (Shapefile)', [QgsProcessing.TypeVectorPoint]))
        self.addParameter(QgsProcessingParameterNumber(self.STREAM_THRESHOLD, 'Umbral de Acumulación de Flujo (Threshold)', type=QgsProcessingParameterNumber.Integer, defaultValue=1000))
        self.addParameter(QgsProcessingParameterNumber(self.SNAP_DIST, 'Distancia de anclaje para Exutorios (Snap distance)', type=QgsProcessingParameterNumber.Double, defaultValue=100))

    def processAlgorithm(self, parameters, context, feedback):
        dem_layer = self.parameterAsRasterLayer(parameters, self.INPUT_DEM, context)
        pour_pts_layer = self.parameterAsVectorLayer(parameters, self.INPUT_POUR_PTS, context)
        threshold = self.parameterAsInt(parameters, self.STREAM_THRESHOLD, context)
        snap_dist = self.parameterAsDouble(parameters, self.SNAP_DIST, context)

        if dem_layer is None or pour_pts_layer is None:
            raise QgsProcessingException('No se encontraron las capas de entrada.')

        dem_crs = dem_layer.crs()
        if dem_crs.isGeographic():
            raise QgsProcessingException('\n🛑 ERROR CRÍTICO: El DEM está en coordenadas geográficas. Por favor, proyéctalo primero.')

        pts_crs = pour_pts_layer.crs()
        if pts_crs != dem_crs:
            feedback.pushInfo('Unificando proyecciones...')
            temp_dir = tempfile.gettempdir()
            reproj_pts = os.path.join(temp_dir, 'wbt_pts_reproj_safe.shp')
            processing.run("native:reprojectlayer", {'INPUT': pour_pts_layer, 'TARGET_CRS': dem_crs, 'OUTPUT': reproj_pts}, context=context, feedback=feedback)
            pts_to_use = reproj_pts
        else:
            pts_to_use = pour_pts_layer

        dem_source = dem_layer.source()
        dem_dir = os.path.dirname(dem_source)
        
        out_vector_streams = os.path.join(dem_dir, 'Vector_streams.shp')
        out_watershed = os.path.join(dem_dir, 'Watershed_polig.shp')
        out_longest_flowpath = os.path.join(dem_dir, 'Longest_flowpath.shp')

        temp_dir = tempfile.gettempdir()
        fill_dem = os.path.join(temp_dir, 'wbt_fill.tif')
        d8_pointer = os.path.join(temp_dir, 'wbt_d8_pntr.tif')
        flow_accum = os.path.join(temp_dir, 'wbt_accum.tif')
        raster_streams = os.path.join(temp_dir, 'wbt_streams.tif')
        snapped_pts = os.path.join(temp_dir, 'wbt_snapped.shp')
        raster_watershed = os.path.join(temp_dir, 'wbt_watershed.tif')

        # 1 al 9: Whitebox Tools
        feedback.pushInfo('1/11 Ejecutando Fill Depressions...')
        processing.run("wbt:FillDepressions", {'dem': dem_layer, 'fix_flats': True, 'flat_increment': 999999999, 'max_depth': 999999999, 'output': fill_dem}, context=context, feedback=feedback)
        feedback.pushInfo('2/11 Ejecutando D8 Pointer...')
        processing.run("wbt:D8Pointer", {'dem': fill_dem, 'esri_pntr': False, 'output': d8_pointer}, context=context, feedback=feedback)
        feedback.pushInfo('3/11 Flow Accumulation...')
        processing.run("wbt:D8FlowAccumulation", {'input': fill_dem, 'out_type': 0, 'log': False, 'clip': False, 'pntr': False, 'esri_pntr': False, 'output': flow_accum}, context=context, feedback=feedback)
        feedback.pushInfo('4/11 Extrayendo cauces...')
        processing.run("wbt:ExtractStreams", {'flow_accum': flow_accum, 'threshold': threshold, 'zero_background': False, 'output': raster_streams}, context=context, feedback=feedback)
        feedback.pushInfo('5/11 Vectorizando cauces...')
        processing.run("wbt:RasterStreamsToVector", {'streams': raster_streams, 'd8_pntr': d8_pointer, 'esri_pntr': False, 'output': out_vector_streams}, context=context, feedback=feedback)
        feedback.pushInfo('6/11 Ajustando exutorios...')
        processing.run("wbt:JensonSnapPourPoints", {'pour_pts': pts_to_use, 'streams': raster_streams, 'snap_dist': snap_dist, 'output': snapped_pts}, context=context, feedback=feedback)
        feedback.pushInfo('7/11 Delimitando cuencas...')
        processing.run("wbt:Watershed", {'d8_pntr': d8_pointer, 'pour_pts': snapped_pts, 'esri_pntr': False, 'output': raster_watershed}, context=context, feedback=feedback)
        feedback.pushInfo('8/11 Poligonizando cuencas...')
        processing.run("wbt:RasterToVectorPolygons", {'input': raster_watershed, 'output': out_watershed}, context=context, feedback=feedback)
        feedback.pushInfo('9/11 Flujo más largo...')
        processing.run("wbt:LongestFlowpath", {'dem': fill_dem, 'basins': raster_watershed, 'output': out_longest_flowpath}, context=context, feedback=feedback)

        # 10. CALCULAR ÍNDICES E INSERTAR EN TABLA DE ATRIBUTOS
        feedback.pushInfo('10/11 Inyectando cálculos en la Tabla de Atributos...')
        try:
            ws_layer = QgsVectorLayer(out_watershed, "ws", "ogr")
            st_layer = QgsVectorLayer(out_vector_streams, "st", "ogr")
            lfp_layer = QgsVectorLayer(out_longest_flowpath, "lfp", "ogr")

            # Cálculos 2D base
            area_m2 = sum([f.geometry().area() for f in ws_layer.getFeatures()])
            perim_m = sum([f.geometry().length() for f in ws_layer.getFeatures()])
            lt_m = sum([f.geometry().length() for f in st_layer.getFeatures()])
            lc_m = sum([f.geometry().length() for f in lfp_layer.getFeatures()])

            A = area_m2 / 1000000.0
            P = perim_m / 1000.0
            Lt = lt_m / 1000.0
            Lc = lc_m / 1000.0

            # Aislar el DEM para extraer Hmax y Hmin seguros
            clip_dem = os.path.join(temp_dir, 'dem_clip_stats.tif')
            processing.run("gdal:cliprasterbymasklayer", {
                'INPUT': dem_layer, 'MASK': out_watershed, 'OUTPUT': clip_dem, 'NODATA': -9999
            }, context=context, feedback=feedback)
            
            stats_res = processing.run("qgis:rasterlayerstatistics", {'INPUT': clip_dem, 'BAND': 1}, context=context, feedback=feedback)
            Hmin = stats_res['MIN']
            Hmax = stats_res['MAX']

            # Fórmulas de Índices
            Kc = 0.28 * (P / math.sqrt(A)) if A > 0 else 0
            Rr = (Hmax - Hmin) / Lc if Lc > 0 else 0
            Dd = Lt / A if A > 0 else 0

            # Insertar en el shapefile de las cuencas
            provider = ws_layer.dataProvider()
            provider.addAttributes([
                QgsField("Area_km2", QVariant.Double),
                QgsField("Perim_km", QVariant.Double),
                QgsField("L_cauce_km", QVariant.Double),
                QgsField("Hmax_m", QVariant.Double),
                QgsField("Hmin_m", QVariant.Double),
                QgsField("Idx_Kc", QVariant.Double),
                QgsField("Idx_Rr", QVariant.Double),
                QgsField("Idx_Dd", QVariant.Double)
            ])
            ws_layer.updateFields()
            
            ws_layer.startEditing()
            for f in ws_layer.getFeatures():
                f["Area_km2"] = round(A, 3)
                f["Perim_km"] = round(P, 3)
                f["L_cauce_km"] = round(Lc, 3)
                f["Hmax_m"] = round(Hmax, 2)
                f["Hmin_m"] = round(Hmin, 2)
                f["Idx_Kc"] = round(Kc, 3)
                f["Idx_Rr"] = round(Rr, 3)
                f["Idx_Dd"] = round(Dd, 3)
                ws_layer.updateFeature(f)
            ws_layer.commitChanges()

        except Exception as e:
            feedback.pushInfo(f"Hubo un detalle con la tabla: {str(e)}")

        # 11. GENERAR GRÁFICOS INDIVIDUALES DEL PERFIL TOPOGRÁFICO EN PNG
        feedback.pushInfo('11/11 Generando Gráficos de los Perfiles Topográficos Individuales (.png)...')
        try:
            dem_dp = dem_layer.dataProvider()
            
            for i, feat in enumerate(lfp_layer.getFeatures()):
                geom = feat.geometry()
                if not geom:
                    continue
                    
                length_total = geom.length()
                distances = []
                elevations = []
                
                # Tomar una muestra de elevación cada 30 metros del cauce
                for d in range(0, int(length_total), 30):
                    pt = geom.interpolate(d).asPoint()
                    val, res = dem_dp.sample(pt, 1)
                    if res and val > -9999: # Evita ruidos de NoData
                        distances.append(d)
                        elevations.append(val)
                        
                if distances:
                    # Crear un lienzo nuevo para CADA cauce
                    fig, ax = plt.subplots(figsize=(10, 4))
                    c = '#005a9c' # Azul estándar para todos los perfiles individuales
                    
                    ax.plot(distances, elevations, color=c, linewidth=2)
                    ax.fill_between(distances, elevations, min(elevations)-10, color=c, alpha=0.2)
                    
                    ax.set_title(f'Perfil Longitudinal - Cauce {i+1}', fontsize=14, fontweight='bold')
                    ax.set_xlabel('Distancia (m)', fontsize=11)
                    ax.set_ylabel('Elevación (m s.n.m.)', fontsize=11)
                    ax.grid(True, linestyle='--', alpha=0.6)
                    
                    # Guardar PNG enumerado en la misma carpeta que el DEM
                    out_png = os.path.join(dem_dir, f'Perfil_Topografico_{i+1}.png')
                    plt.savefig(out_png, dpi=300, bbox_inches='tight')
                    plt.close(fig) # Cierra el archivo actual para no mezclar el siguiente
                    
                    feedback.pushInfo(f'Gráfico del Cauce {i+1} guardado con éxito en: {out_png}')
                
        except Exception as e:
            feedback.pushInfo(f"No se pudo generar el gráfico: {str(e)}")

        feedback.pushInfo('\n¡Proceso 100% completado! Revisa la tabla de atributos de tu cuenca y tu carpeta.')
        return {}
