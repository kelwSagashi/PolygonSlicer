import matplotlib.pyplot as plt
from shapely.geometry import Polygon
from shapely.validation import make_valid
import numpy as np

class GridPolygonsSlicer:
    def __init__(self, polygon: list[tuple[float, float]], subdivisions: tuple[int, int]=[1, 1]):
        self.polygon = polygon
        self.subdivisions = subdivisions

    def calc_area(self, polygon=None):
        if polygon is None:
            polygon = self.polygon

        result = 0
        for i in range(len(polygon)):
            p0, p1 = polygon[i], polygon[(i + 1) % len(polygon)]
            result += p0[0] * p1[1] - p1[0] * p0[1]
        return abs(result / 2)

    def calc_centroid(self, polygon):
        if polygon is None:
            polygon = self.polygon

        area = self.calc_area(polygon)
        if area == 0:
            raise ValueError("A área do polígono é zero. Verifique a validade do polígono.")

        xs, ys = 0, 0
        for i in range(len(polygon)):
            p0, p1 = polygon[i], polygon[(i + 1) % len(polygon)]
            factor = (p0[0] * p1[1] - p1[0] * p0[1])
            xs += (p0[0] + p1[0]) * factor
            ys += (p0[1] + p1[1]) * factor
        centroid_x = xs / (6 * area)
        centroid_y = ys / (6 * area)
        
        return (centroid_x, centroid_y)

    def split_ortho(self, polygon, num_divisions: tuple[int, int]):
        plgn = make_valid(Polygon(polygon))
        min_x, min_y, max_x, max_y = plgn.bounds

        x_num, y_num = num_divisions
        
        x_coords = np.linspace(min_x, max_x, x_num + 1)
        y_coords = np.linspace(min_y, max_y, y_num + 1)
        
        grid_polygons = []
        for i in range(x_num):
            for j in range(y_num):
                x0, x1 = x_coords[i], x_coords[i + 1]
                y0, y1 = y_coords[j], y_coords[j + 1]
                
                # Define the rectangular grid cell
                rect = Polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
                
                # Intersect with the original polygon to get the actual grid cell within the polygon
                intersection = plgn.intersection(rect)
                if not intersection.is_empty:
                    if intersection.geom_type == 'Polygon':
                        grid_polygons.append(list(intersection.exterior.coords))
                    elif intersection.geom_type == 'MultiPolygon':
                        for poly in intersection:
                            grid_polygons.append(list(poly.exterior.coords))
        
        return grid_polygons

    def compute(self, subdivisions: tuple[int, int]=None, polygon=None):
        if polygon is None:
            polygon = self.polygon

        if subdivisions is None:
            subdivisions = self.subdivisions
        
        # Generate the specified number of subdivisions
        parts = self.split_ortho(polygon, subdivisions)
        self.parts = parts

        return parts

    def plot(self):
        # Generate the plot for the polygons
        fig, ax = plt.subplots(figsize=(6, 6))

        for p in self.parts:
            ax.add_patch(plt.Polygon(p, edgecolor='k'))

        ax.autoscale()
        plt.tight_layout()
        plt.show()