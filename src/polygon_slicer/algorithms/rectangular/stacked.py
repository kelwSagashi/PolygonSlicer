import sys
from shapely.geometry import GeometryCollection, LineString, mapping, Polygon, MultiPolygon, Point
from shapely.geometry.base import BaseGeometry, BaseMultipartGeometry
from shapely.ops import SplitOp, unary_union
from shapely.geometry import shape
from shapely.affinity import scale, rotate
from shapely import to_geojson
import shapely.wkt as WKT
from enum import Enum
import io
import json
import fiona
from shapely.ops import transform
from pyproj import Proj, Transformer, CRS, Geod
import math
from geopandas import GeoDataFrame
import geopandas as gpd
import tempfile

class BrentError(Exception):
	"""
	* Simple class used for exceptions from Brent's Method.
	"""
	def __init__(self, value):
		self.value = value
	def __str__(self):
		return repr(self.value)
    
BXMIN = 0
BYMIN = 1
BXMAX = 2
BYMAX = 3

class StackedPolygonSlicerManager():
    def __init__(
            self, 
            file_name: str, 
            outFilePath: str, 
            absorb_flag: bool, 
            direction: int, 
            tolerance: float, 
            offset: float, 
            mode: str, 
            area=1, 
            cuts=1, 
            scale_of: float=1.0, 
            angle: float = 0.0
        ):

        # load arguments into class variables
        try:
            self.scale_of = scale_of

            self.angle = angle

            self.geometries = []

            subfeatures = []

            total_area = 0.0

            self.aream2 = 0.0

            gdf: GeoDataFrame = gpd.read_file(file_name)

            # Ensures that the GeoDataframe has only one geometry in the index
            gdf = StackedPolygonSlicerManager.format_geodataframe(gdf)

            self.original_crs = gdf.crs
            self.crs_estimate = gdf.estimate_utm_crs()

            if gdf.crs.is_geographic:
                gdf = gdf.to_crs(self.crs_estimate)
            
            # Exibir CRS projetado
            print(f'CRS projetado: {gdf.crs}')
            print(f'area projetada: {gdf.geometry.area.sum()}')
            projected_area = gdf.geometry.area.sum()
            
            ## put the layer into a subfeature list
            for _, row in gdf.iterrows():
                geometry = row.geometry

                self.origin = geometry.centroid

                geometry = self.scale_geometry(geometry, self.scale_of, self.origin)

                geometry = shape(self.rotate_geometry(geometry, self.angle, self.origin))

                buffered_geom = geometry.buffer(0, 15)

                subfeatures = [x for x in GeometryCollection(buffered_geom).geoms]

                total_area += geometry.area

            print(f'Area Total: {total_area}')

            cuts_subdivisions = 1

            if mode == CUTMODE.Cuts.name:
                cuts_subdivisions = cuts
                if cuts_subdivisions <= 0:
                    cuts_subdivisions = 1
            elif mode == CUTMODE.Area.name:
                target_area = area
                if target_area <= float(0.0001):
                    target_area = projected_area
                    # target_area = StackedPolygonSlicer.totalArea(layer)
                cuts_subdivisions = (projected_area - offset) / target_area
            else:
                cuts_subdivisions = 1

            print(f'area received: {area}')
            print(f'cuts_subdivisons: {cuts_subdivisions}')
            self.slicers: list[StackedPolygonSlicer] = []

            ## Calculate individual area
            id = 0
            for subfeature in subfeatures:
                proportion = (subfeature.area * 1) / total_area
                subfeature_cut = round(proportion * cuts_subdivisions)
                print(f'subfeature area: {subfeature.area}')
                print(f'cuts sub: {cuts_subdivisions}')
                print(f'proportion: {proportion}')
                print(f'subfeature cuts: {subfeature_cut}')

                geojson_obj = {
                    "type": "FeatureCollection",
                    "totalFeatures": 1,
                    "features": [
                        {
                            "id": id,
                            "type": "Feature",
                            "geometry": mapping(subfeature),
                            "geometry_name": "",
                            "properties": {}
                        }
                    ]
                }

                geojson_str = json.dumps(geojson_obj)
                geojson_bytes = io.BytesIO(geojson_str.encode('utf-8'))
                
                __layer__ = fiona.open(geojson_bytes, driver='GeoJSON')

                self.slicers.append(
                    StackedPolygonSlicer(
                        __layer__, 
                        outFilePath, 
                        absorb_flag, 
                        direction, 
                        tolerance, 
                        offset, 
                        'Cuts', 
                        1, 
                        subfeature_cut
                    )
                )
                id += 1
                print("Stacked PolygonSlicer Manager initialized!")

            
        except Exception as e:
            print("manager: ", e)

    def run(self):
        try:
            for slicer in self.slicers:
                for poly, complete, success, error in slicer.run():
                    if not slicer.geometry_generated.is_empty:
                        rescaled_geom = self.scale_geometry(slicer.geometry_generated, 1/self.scale_of, self.origin)
                        rescaled_geom = shape(self.rotate_geometry(rescaled_geom, -self.angle, self.origin))
                        self.geometries.append(rescaled_geom)

                    rescaled_shp = self.scale_geometry(poly, 1/self.scale_of, self.origin)
                    rescaled_shp = shape(self.rotate_geometry(rescaled_shp, -self.angle, self.origin))
                    yield StackedPolygonSlicerManager.JsonGenerator(rescaled_shp, complete, success, error, self.crs_estimate, self.original_crs)

        except Exception as e:
            print("manager run: ", e)

    def scale_geometry(self, shp, scale_of, origin):
        return scale(shp, xfact=scale_of, yfact=scale_of, origin=origin)
    
    def rotate_geometry(self, shp, angle, origin):
        return rotate(shp, angle, origin)
    
    @staticmethod
    def format_geodataframe(gdf) -> GeoDataFrame:
        combined_geom = gdf.geometry.union_all()
        new_gdf = gpd.GeoDataFrame(geometry=[combined_geom], crs=gdf.crs)
        return new_gdf
    
    @staticmethod
    def JsonGenerator(geom: BaseGeometry, complete=False, success=True, error='', estimate_crs=None, original_crs=None):
        try:
            gdf_temp = gpd.GeoSeries([geom], crs=estimate_crs)
            area_m2 = gdf_temp.geometry[0].area
            area_km2 = area_m2 / 1_000_000
            gdf_temp = gdf_temp.to_crs(original_crs)

            # after return to original crs
            centroid = gdf_temp.geometry[0].centroid
            degree_area = gdf_temp.geometry[0].area
            
            return json.dumps({
                "deg2": degree_area,
                "m2": area_m2,
                "m2_approach": degree_area * (111321 * (111321 * math.cos(math.radians( int((centroid.x + 180) // 6) + 1 ) ** 2 ))),
                "km2": area_km2,
                "ha": area_m2/10_000,
                "latitude": centroid.y,
                "longitude": centroid.x,
                "wkt": gdf_temp.geometry.to_wkt()[0],
                "geojson": json.loads(gdf_temp.to_json()),
                "complete": complete, 
                "success": success, 
                "error": error,
            }) + "\n"
        except Exception as e:
            print(f'JsonGenerator error: {e}')
            return json.dumps({
                "error": f"Error in JsonGenerator: {e}",
                "complete": False,
                "success": False
            }) + "\n"
            

    @staticmethod
    def open_wkt_or_geojson(geojson=None, wkt=None):
        try:
            with tempfile.NamedTemporaryFile(suffix='.geojson', delete=False, mode='w') as temp_file:
                if geojson:
                    # Se for GeoJSON, apenas escreve no arquivo
                    temp_file.write(json.dumps(geojson))
                elif wkt:
                    # Se for WKT, converte para GeoJSON e escreve
                    geometry = WKT.loads(wkt)  # Converte WKT para Shapely Geometry
                    geojson_obj = {
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "geometry": mapping(geometry),
                                "properties": {}
                            }
                        ]
                    }
                    temp_file.write(json.dumps(geojson_obj))
                return open(temp_file.name, 'r'), 200, None
        except Exception as e:
            return None, 400, str(e)

    @staticmethod
    def GeoJsonGenerator(geom=None, wkt_string=None):
        try:
            __wkt__ = None

            if geom:
                __wkt__ = geom.wkt
            elif wkt_string:
                __wkt__ = wkt_string
            else:
                __wkt__ = Polygon().wkt

            geometry = WKT.loads(__wkt__)

            gj = json.loads(to_geojson(geometry, 2))

            return gj
        
        except Exception as e:
            print(f"Generate geojson: {e}")
            return json.loads(
                json.dumps({
                    'error': str(e)
                })
            )

class CUTMODE(Enum):
    Area='Area'
    Cuts='Cuts'

class StackedPolygonSlicer():

    def __init__(self, layer, outFilePath: str, absorb_flag: bool, direction: int, tolerance: float, offset: float, mode: str, area=1, cuts=1):
        # load arguments into class variables
        try:
            self.layer = layer
            self.offset = offset
            self.outFilePath = outFilePath
            self.absorb_flag = absorb_flag
            self.direction = direction
            self.tolerance = tolerance
            self.exception = None
            self.geometries = []
            self.geometry_generated = None

            self.cuts = cuts

            if mode == CUTMODE.Cuts.name:
                print('Cut mode')
                cuts_subdivisions = cuts
                if cuts_subdivisions <= 0:
                    cuts_subdivisions = 1
                target_area = (StackedPolygonSlicer.totalArea(layer) / float(cuts_subdivisions) + self.offset)
                self.target_area = target_area
            elif mode == CUTMODE.Area.name:
                print('Area mode')
                target_area = area
                if target_area <= float(0.0001):
                    target_area = StackedPolygonSlicer.totalArea(layer)
                self.target_area = target_area
            else:
                self.target_area = StackedPolygonSlicer.totalArea(layer)
        except Exception as e:
            print(e)

    def brent(self, xa, xb, xtol, ftol, max_iter, geom, fixedCoord1, fixedCoord2, targetArea, horizontal, forward):
        # standard for iterative algorithms
        EPS = sys.float_info.epsilon

        ''' BASIC ERROR CHECKING (INTERVAL VALIDITY) '''
        print('BASIC ERROR CHECKING (INTERVAL VALIDITY)')

        if abs(xb - xa) < EPS:
            # raise BrentError("Initial bracket smaller than system epsilon.")
            self.exception = BrentError("Initial bracket smaller than system epsilon.")
            return False
        
        print('Brent Check lower bound')
        fa = self.f(xa, geom, fixedCoord1, fixedCoord2, targetArea, horizontal, forward)   # first function call
        if abs(fa) < ftol:
            # raise BrentError("Root is equal to the lower bracket")
            self.exception = BrentError("Root is equal to the lower bracket")
            return False
        

        # check upper bound
        print('Brent check upper bound')
        fb = self.f(xb, geom, fixedCoord1, fixedCoord2, targetArea, horizontal, forward)   # second function call
        if abs(fb) < ftol:
            # raise BrentError("Root is equal to the upper bracket")
            self.exception = BrentError("Root is equal to the upper bracket")
            return False

        print('Brent check if the root is bracketed')
        # check if the root is bracketed.
        if fa * fb > 0.0:	# this is checking for different signs (to be sure we are either side of 0)
            # raise BrentError("Root is not bracketed.")
            self.exception = BrentError("Root is not bracketed.")
            return False
        
        ''' START CALCULATION '''
        print('Start Brent Calculation')

        # if the area from a is smaller than b, switch the values
        if abs(fa) < abs(fb):
            xa, xb = xb, xa
            fa, fb = fb, fa

        # initialise c at a (therefore at the one with the biggest area to the right of it)
        xc, fc = xa, fa

        # init mflag
        mflag = True

        # do until max iterations is reached
        print('Doing brent iterations')
        for i in range(max_iter):

            # try to calculate `xs` by using inverse quadratic interpolation...
            if fa != fc and fb != fc:
                xs = (xa * fb * fc / ((fa - fb) * (fa - fc)) + xb * fa * fc / ((fb - fa) * (fb - fc)) + xc * fa * fb / ((fc - fa) * (fc - fb)))
            else:
                # ...if you can't, use the secant rule.
                xs = xb - fb * (xb - xa) / (fb - fa)

            # check if the value of `xs` is acceptable, if it isn't use bisection.
            if ((xs < ((3 * xa + xb) / 4) or xs > xb) or
                (mflag == True	and (abs(xs - xb)) >= (abs(xb - xc) / 2)) or
                (mflag == False and (abs(xs - xb)) >= (abs(xc - d) / 2)) or
                (mflag == True	and (abs(xb - xc)) < EPS) or
                (mflag == False and (abs(xc - d)) < EPS)):

                # overwrite unacceptable xs value with result from bisection
                xs = (xa + xb) / 2
                mflag = True
            else:
                mflag = False

            ''' THE ABOVE BLOCK USED BRENT'S METHOD TO GET A SUGGESTED VALUE FOR S,
                THE BELOW BLOCK CHECKS IF IT IS GOOD, AND IF NOT SEEKS A NEW VALUE '''

            # get the value from f using the new xs value
            fs = self.f(xs, geom, fixedCoord1, fixedCoord2, targetArea, horizontal, forward) # repeated function call

            # if the value (ideally 0) is less than the specified tolerance, return
            if abs(fs) < ftol:
                return xs

            # if the bracket has become smaller than the tolerance (but the value wasn't reached, something is wrong)
            # this can indicate the 'W' condition, where decreasing the interval increases the size of the resulting area
            if abs(xb - xa) < xtol:
                # raise BrentError("Bracket is smaller than tolerance.")
                self.exception = BrentError("Bracket is smaller than tolerance.")
                return False

            # d is assigned for the first time here; it won't be used above on the first iteration because mflag is set
            d = xc	# it is just used in Brent's checks, not in the calculation per se

            # move c to b
            xc, fc = xb, fb

            # move one of the interval edges to the new point, such that zero remains within the interval
            # if the areas from a and s (current result) are same sign, move b to s, otherwise, move a to s
            if fa * fs < 0:			# different signs
                xb, fb = xs, fs
            else:					# same sign
                xa, fa = xs, fs

            # if the area from a is smaller than b, switch the values
            if abs(fa) < abs(fb):
                xa, xb = xb, xa
                fa, fb = fb, fa

        # this isn't as good (ran out of iterations), but seems generally fine
        return xs	# NB: increasing the number of iterations doesn't seem to get any closer

    def splitPoly(self, polygon, splitter, horizontal, forward):
        try:
            poly = polygon

            splitter = LineString(splitter)
            
            polys = [x for x in shape(GeometryCollection(SplitOp().split(poly, splitter))).geoms]
            self.result = polys

            res = True if len(polys) > 1 else False

            # polys_multipart = [x for x in GeometryCollection(poly).geoms]
            # polys.extend(polys_multipart)

            ''' SORT RIGHT, LEFT, RESIDUAL '''

            # Verify that more than one polygon was returned
            if res and len(polys) > 1:
                if forward:  # Cutting from the bottom left
                    if horizontal:  # Cut from the bottom
                        maxy = float('-inf')
                        for i in range(len(polys)):
                            p = polys[i].bounds[BYMAX] # ymax
                            if p > maxy:
                                maxy = p
                                maxyi = i
                        left = polys.pop(maxyi)

                        miny = float('inf')
                        for i in range(len(polys)):
                            p = polys[i].bounds[BYMIN] # ymin
                            if p < miny:
                                miny = p
                                minyi = i
                            elif p == miny:
                                if polys[i].bounds[BXMIN] < polys[minyi].bounds[BXMIN]:
                                    minyi = i
                        right = polys.pop(minyi)

                    else:  # Cutting from the left
                        # left is the rightest one
                        maxx = float('-inf')
                        for i in range(len(polys)):
                            p = polys[i].bounds[BXMAX]
                            if p > maxx:
                                maxx = p
                                maxxi = i
                        left = polys.pop(maxxi)

                        # right is the leftest one
                        minx = float('inf')
                        for i in range(len(polys)):
                            p = polys[i].bounds[BXMIN]
                            if p < minx:
                                minx = p
                                minxi = i
                            elif p == minx:		# if there is a tie for which is the rightest, get the rightest in the other dimension
                                if polys[i].bounds[BYMIN] < polys[minxi].bounds[BYMIN]:	# bottom
                                    minxi = i
                        right = polys.pop(minxi)

                else:  # Cutting from top / right
                    if horizontal:  # Cut from the top
                        # left is the bottom one
                        miny = float('inf')
                        for i in range(len(polys)):
                            p = polys[i].bounds[BYMIN]
                            if p < miny:
                                miny = p
                                minyi = i
                        left = polys.pop(minyi)

                        # right is the top one
                        maxy = float('-inf')
                        for i in range(len(polys)):
                            p = polys[i].bounds[BYMAX]
                            if p > maxy:
                                maxy = p
                                maxyi = i
                            elif p == maxy:		# if there is a tie for which is the rightest, get the rightest in the other dimension
                                if polys[i].bounds[BXMAX] > polys[maxyi].bounds[BXMAX]:
                                    maxyi = i
                        right = polys.pop(maxyi)
                    
                    else:
                        # left is the leftest one
                        minx = float('inf')
                        for i in range(len(polys)):
                            p = polys[i].bounds[BXMIN]
                            if p < minx:
                                minx = p
                                minxi = i
                        left = polys.pop(minxi)

                        # right is the rightest one
                        maxx = float('-inf')
                        for i in range(len(polys)):
                            p = polys[i].bounds[BXMAX]
                            if p > maxx:
                                maxx = p
                                maxxi = i
                            elif p == maxx:		# if there is a tie for which is the rightest, get the rightest in the other dimension
                                if polys[i].bounds[BYMAX] > polys[maxxi].bounds[BYMAX]:
                                    maxxi = i
                        right = polys.pop(maxxi)

                # work out if any remaining polygons are contiguous with left or not
                contiguous = []
                noncontiguous = []
                if len(polys) > 0:
                    for j in polys:
                        if left.touches(j):
                            contiguous.append(j)
                        else:
                            noncontiguous.append(j)

                    if len(contiguous) > 0:
                        contiguous += [left]
                        left = shape(unary_union(contiguous))

                # Return the two sections (left and right) plus any noncontiguous polygons
                return left, right, noncontiguous

            else:
                print("Polygon division failed. No valid polygons returned.")
        except Exception as e:
            print("SplitPolygon fn: ", e)
            raise e

    def getSliceArea(self, slice_coord, poly, fixed_coord1, fixed_coord2, horizontal, forward):
        try:
            """
            Splits a polygon to a defined distance from the minimum value for the selected dimension
            and returns the area of the resulting polygon.
            """
            # Construct the splitter line for the polygon
            if horizontal:
                splitter = [(fixed_coord1, slice_coord), (fixed_coord2, slice_coord)]  # Horizontal split
            else:
                splitter = [(slice_coord, fixed_coord1), (slice_coord, fixed_coord2)]  # Vertical split

            # Split the polygon
            left, right, residual = self.splitPoly(poly, splitter, horizontal, forward)

            # Return the area of the cut-off portion (right)
            return right.area
        except Exception as e:
            print("getSliceArea fn: ", e)
            raise e

    def f(self, slice_coord, poly, fixed_coord1, fixed_coord2, target_area, horizontal, forward):
        try:
            """
            Splits a polygon and returns the difference between the resulting polygon area (right of the line)
            and the desired target area.
            """
            return self.getSliceArea(slice_coord, poly, fixed_coord1, fixed_coord2, horizontal, forward) - target_area
        except Exception as e:
            raise e
        
    @staticmethod
    def totalArea(layer):
        totalArea = 0
        for feat in layer:
            shp = shape(feat['geometry'])
            if isinstance(shp, BaseMultipartGeometry):
                for p in shp.geoms:
                    totalArea += p.area
            else:
                totalArea += shp.area 

        return totalArea

    def run(self):
        try:
            layer = self.layer
            target_area = self.target_area
            absorb_flag = self.absorb_flag
            direction = self.direction
            
            t = self.tolerance
            buffer = 1e-6

            if direction < 2:
                horizontal_flag = True
            else:
                horizontal_flag = False

            # True = cut from bottom / left, False = cut from top / right
            if (direction == 0 or direction == 2):
                forward_flag = True
            else:
                forward_flag = False
                            
            ERROR_FLAG_0 = False
            ERROR_FLAG_1 = False
            ERROR_FLAG_2 = False
            ERROR_FLAG_3 = False

            subfeatures = []

            j = 0

            totalArea = StackedPolygonSlicer.totalArea(layer)

            totalDivisions = totalArea // target_area

            print(f'Total Divisions: {totalArea}/{target_area} = {totalDivisions}')

            if target_area < t:
                raise Exception('The target area reported is smaller than the tolerance you entered, try changing the tolerance')
            
            for feat in layer:
                geom = shape(feat['geometry'])

                if isinstance(geom, BaseGeometry):
                    print('Is geometry Instance')
                    bufferedPolygon = geom.buffer(0, 15)

                    if bufferedPolygon is None:
                        print(f"Polygon could not be buffered, ignoring feature {feat['id']}")
                        continue

                    subfeatures = []
                    # subfeatures += [x for x in GeometryCollection(bufferedPolygon).geoms]

                    subfeatures.append(bufferedPolygon)

                    print(f'Subfeatures={subfeatures}')
                    
                    for poly in subfeatures:
                        poly = shape(poly)
                        nPolygons = int(poly.area // target_area)

                        if nPolygons == 0:
                            nPolygons = 1

                        if absorb_flag:
                            targetArea = target_area + ((poly.area % target_area) / nPolygons)
                        else:
                            targetArea = target_area

                        sq = targetArea**0.5

                        while poly.area > targetArea + t:
                            bounds = poly.bounds
                            print(f'bounds={poly.bounds}')

                            if horizontal_flag:
                                interval = bounds[1] + buffer, bounds[3] - buffer
                                fixedCoords = bounds[0], bounds[2]
                            else:
                                interval = bounds[0] + buffer, bounds[2] - buffer
                                fixedCoords = bounds[1], bounds[3]
                            
                            
                            print(f'{interval[1]}, {interval[0]}')

                            if (interval[1]-interval[0]) > sq:
                                print(f'({interval[1]-interval[0]}) > {sq}: fwdflag={forward_flag}')

                                
                                if forward_flag:
                                    sqArea = self.getSliceArea(interval[0] + sq - buffer, poly, fixedCoords[0], fixedCoords[1], horizontal_flag, forward_flag)
                                else:
                                    sqArea = self.getSliceArea(interval[1] - sq + buffer, poly, fixedCoords[0], fixedCoords[1], horizontal_flag, forward_flag)
                                print(f'sqArea={sqArea}')
                                
                                nSubdivisions = int(round(sqArea / targetArea))
                                print(f'nSubdivisions={nSubdivisions}')

                                # if the answer is 0, make it 1...
                                if nSubdivisions == 0:
                                    nSubdivisions = 1

                                # make a backup copy to reset if we move from ERROR_FLAG_0 to ERROR_FLAG_1
                                nSubdivisions2 = nSubdivisions

                                while True:
                                    initialTargetArea = nSubdivisions * targetArea
                                    
                                    print('Init brent method')
                                    result = self.brent(interval[0], interval[1], 1e-6, t, 500, poly, fixedCoords[0], fixedCoords[1], initialTargetArea, horizontal_flag, forward_flag)
                                    print(f'Brent result {result}')
                                    if result:
                                        break
                                    else:
                                        # is it a W condition error?
                                        if self.exception.value == "Bracket is smaller than tolerance.":
                                            print('Bracket is smaller than tolerance.')
                                            # ...increase number of subdivisions and go around again
                                            nSubdivisions += 1
                                            continue
                                        # not a W condition error
                                        else:
                                            # set flag and stop trying to adjust nSubdivisions
                                            print('set flag and stop trying to adjust nSubdivisions')
                                            ERROR_FLAG_0 = True
                                            break

                                if ERROR_FLAG_0:
                                    nSubdivisions = nSubdivisions2
                                    limit = 1
                                    while nSubdivisions >= limit:
                                        if nSubdivisions == limit:
                                            ERROR_FLAG_1 = True

                                        initialTargetArea = nSubdivisions * targetArea
                                        print('Init Brent in ERROR FLAG 0')
                                        result = self.brent(interval[0], interval[1], 1e-6, t, 500, poly, fixedCoords[0], fixedCoords[1], initialTargetArea, horizontal_flag, forward_flag)
                                        print(f'Brent result {result}')
                                        if result:
                                            break
                                        # otherwise, there must be an exception
                                        else:
                                            # ...increase number of subdivisions and go around again
                                            nSubdivisions -= 1
                                            continue

                                if ERROR_FLAG_1:
                                    ERROR_FLAG_0 = False
                                    ERROR_FLAG_1 = False

                                    print("Decreasing number of subdivisions didn't work, try playing with direction... (Division)")

                                    if ERROR_FLAG_2 == False:
                                        # log that this has been tried
                                        ERROR_FLAG_2 = True
                                        print("Reversing movement direction (Division)")

                                        # reverse the direction of movement and try again
                                        forward_flag = not forward_flag
                                        continue

                                    elif ERROR_FLAG_3 == False:
                                        # un-log 2, meaning that it will run again and so try the 4th direction
                                        ERROR_FLAG_2 = False

                                        # log that this has been tried
                                        ERROR_FLAG_3 = True
                                        print("Reversing cutline direction (Division)")

                                        # reverse the cutline direction and try again
                                        horizontal_flag = not horizontal_flag
                                        continue
                                    else:
                                        ''' WRITE THE UNSPLITTABLE POLYGON TO THE SHAPEFILE ANYWAY '''
                                        # add the geometry to the feature
                                        self.geometries.append(poly)
                                        self.geometry_generated = poly
                                        yield StackedPolygonSlicer.getYield(poly)



                                        # increment feature counter and
                                        j+=1

                                        # log that there was a problem
                                        print("There was an un-dividable polygon in this dataset.")

                                        # on to the next one, hopefully with more luck!
                                        continue

                                ERROR_FLAG_0 = False
                                ERROR_FLAG_1 = False
                                ERROR_FLAG_2 = False
                                ERROR_FLAG_3 = False

                                # create the desired cutline as lists of QgsPoints
                                if horizontal_flag:
                                    line = [(fixedCoords[0], result), (fixedCoords[1], result)] # horizontal split
                                else:
                                    line = [(result, fixedCoords[0]), (result, fixedCoords[1])] # vertical split

                                # calculate the resulting polygons - poly will be sliced again, initialSlice will be subdivided
                                poly, initialSlice, residuals = self.splitPoly(poly, line, horizontal_flag, forward_flag)

                                # put the residuals in the list to be processed
                                subfeatures.extend(residuals)

                            else:
                                initialSlice = shape(poly)
                                poly = GeometryCollection([[]])

                                # what is the nearest number of subdivisions of targetArea that could be extracted from that slice? (must be at least 1)
                                # TODO: verify this doesn't need rounding
                                nSubdivisions = int(initialSlice.area // targetArea) # shouldn't need rounding...
                                if nSubdivisions == 0:
                                    nSubdivisions = 1
                            
                            for k in range(nSubdivisions-1):	# nCuts = nPieces - 1
                                # the bounds are used for the interval
                                sliceBounds = initialSlice.bounds
                                
                                # get the slice direction (opposite to main direction)
                                sliceHorizontal = not horizontal_flag

                                if sliceHorizontal:
                                    # get interval and fixed coordinates
                                    sliceInterval = sliceBounds[1] + buffer, sliceBounds[3] - buffer # buffer otherwise there won't be an intersection between polygon and cutline!
                                    sliceFixedCoords = sliceBounds[0], sliceBounds[2]
                                else:
                                    # get interval and fixed coordinates
                                    sliceInterval = sliceBounds[0] + buffer, sliceBounds[2] - buffer # buffer otherwise there won't be an intersection between polygon and cutline!
                                    sliceFixedCoords = sliceBounds[1], sliceBounds[3]

                                # restore the tolerance (may be adjusted in the below loop)
                                tol = t

                                while True:
                                    print('Init Brent In for')
                                    sliceResult = self.brent(sliceInterval[0], sliceInterval[1], 1e-6, tol, 500, initialSlice, sliceFixedCoords[0], sliceFixedCoords[1], targetArea, sliceHorizontal, forward_flag)
                                    print(f'Brent result {sliceResult}')
                                    # stop searching if result is found
                                    if sliceResult:
                                        break
                                    else: 
                                        if self.exception.value == "Bracket is smaller than tolerance.":
                                            print(self.exception.value + ": increasing tolerance (Subdivision)")

                                            # double the tolerance and try again
                                            tol *= 2
                                            continue

                                        # otherwise, give up and try something else
                                        else:
                                            # set the flag that this has been tried and move on
                                            ERROR_FLAG_1 = True
                                            break

                                if ERROR_FLAG_1 and not ERROR_FLAG_2: # (NB: Subdivision does not use Errorflag 0)
                                    # log that this has been tried
                                    ERROR_FLAG_2 = True
                                    print("Reversing movement direction (Subdivision)")

                                    # reverse the direction of movement and try again
                                    forward_flag = not forward_flag
                                    continue
                                elif ERROR_FLAG_1 and not ERROR_FLAG_3:
                                    # log that this has been tried
                                    ERROR_FLAG_3 = True
                                    print("Reversing cutline direction (Subdivision):")

                                    # reverse the cutline direction and pass back to the outer division to try again in the opposite direction (otherwise we would get long thin strips, not squares)
                                    horizontal_flag = not horizontal_flag
                                    break

                                ERROR_FLAG_1 = False
                                ERROR_FLAG_2 = False
                                ERROR_FLAG_3 = False

                                if horizontal_flag:
                                    sliceLine = [(sliceResult, sliceFixedCoords[0]), (sliceResult, sliceFixedCoords[1])]	# horizontal split
                                else:
                                    sliceLine = [(sliceFixedCoords[0], sliceResult), (sliceFixedCoords[1], sliceResult)]	# vertical split

                                # calculate the resulting polygons - initialSlice becomes left (to be chopped again)
                                initialSlice, right, residuals = self.splitPoly(initialSlice, sliceLine, sliceHorizontal, forward_flag)

                                # put the residuals in the list to be processed
                                subfeatures.extend(residuals)

                                '''Write out polygons'''
                                self.geometries.append(right)
                                self.geometry_generated = right
                                yield StackedPolygonSlicer.getYield(right)


                                j+=1

                            self.geometries.append(initialSlice)
                            self.geometry_generated = initialSlice
                            yield StackedPolygonSlicer.getYield(initialSlice)


                            j+=1

                        try:
                            
                            j+=1
                            self.geometries.append(poly)
                            self.geometry_generated = poly
                            yield StackedPolygonSlicer.getYield(poly)


                        except:
                            pass
                else:
                    print("Whoops! That dataset isn't polygons!")
                    # raise Exception("Whoops! That dataset isn't polygons!")
                    self.exception = Exception("Whoops! That dataset isn't polygons!")
                    self.geometry_generated = Polygon()
                    yield StackedPolygonSlicer.getYield(Polygon(), True, False, str(self.exception))
                    return False

            if len(self.geometries) > 0:
                self.geometry_generated = Polygon()
                yield StackedPolygonSlicer.getYield(MultiPolygon(self.geometries), True, True)
                return True
            else:
                self.geometry_generated = Polygon()
                yield StackedPolygonSlicer.getYield(Polygon(), True, False)
                return False
        
        except Exception as e:
            self.exception = e
            print('Run fn: ', e)
            if str(e) == "'numpy.ndarray' object has no attribute 'area'":
                self.geometry_generated = Polygon()
                yield StackedPolygonSlicer.getYield(MultiPolygon(self.geometries), True, True)
            else:
                self.geometry_generated = Polygon()
                yield StackedPolygonSlicer.getYield(Polygon(), True, False, str(e))
            return False

    @staticmethod
    def getYield(poly: BaseGeometry, complete=False, success=True, error=''):
        return (poly, complete, success, error)            
