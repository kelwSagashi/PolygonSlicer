import matplotlib.pyplot as plt
from shapely.geometry import Polygon
from shapely.validation import make_valid

class RectPolygonsSlicer:
    def __init__(self, polygon: list[tuple[float, float]]):
        self.polygon = polygon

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

    def split_ortho(self, polygon=None):
        if polygon is None:
            polygon = self.polygon
        
        plgn = make_valid(Polygon(polygon))

        ps = self.calc_centroid(plgn.exterior.coords)
        x = [p[0] for p in plgn.exterior.coords]
        y = [p[1] for p in plgn.exterior.coords]
        parts = [[]]

        split_index = 0 if (max(x) - min(x)) > (max(y) - min(y)) else 1

        for i in range(len(plgn.exterior.coords) - 1):
            p0, p1 = plgn.exterior.coords[i], plgn.exterior.coords[i + 1]
            parts[-1].append(p0)
            if (p0[split_index] < ps[split_index] and ps[split_index] < p1[split_index]) or \
            (p0[split_index] > ps[split_index] and ps[split_index] > p1[split_index]):
                BA, BX, BE = p0[split_index], ps[split_index], p1[split_index]
                HA, HE = p0[(split_index + 1) % 2], p1[(split_index + 1) % 2]
                HX = HA + (BX - BA) * (HE - HA) / (BE - BA)

                psplit = [0, 0]
                psplit[split_index] = ps[split_index]
                psplit[(split_index + 1) % 2] = HX
                parts[-1].append(tuple(psplit))
                parts.append([tuple(psplit)])
        return (parts[1], parts[2] + parts[0])

    def compute(self, subdivisions=1, polygon=None):
        if polygon is None:
            polygon = self.polygon

        # Gera o gráfico final para o polígono fornecido
        parts = [self.polygon]

        for _ in range(subdivisions):
            new_parts = []
            for p in parts:
                new_parts.extend(self.split_ortho(p))
            parts = new_parts
        

        self.parts = parts

        return new_parts