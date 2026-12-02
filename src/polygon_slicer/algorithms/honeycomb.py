from shapely.geometry import Polygon, Point, MultiPoint, MultiPolygon
import numpy as np
from  sklearn.cluster import KMeans
from shapely.ops import voronoi_diagram

class HivePolygonsSlicer:
    def __init__(self, polygon: Polygon, n_clusters: int, num_points: int):
        self.polygon = polygon
        self.num_points = num_points
        self.n_clusters = n_clusters

    def compute(self):
        self.randomPoints()
        self.convertPointsCoordinates()
        self.clusterPoints()
        self.convexHulls()
        self.convexHullsCentroids()
        self.voronoiPolygon()
        self.makeIntersection()

    def randomPoints(self, num_points:int=None):
        if num_points is None:
            num_points = self.num_points

        min_x, min_y, max_x, max_y = self.polygon.bounds
        points = []
        while len(points) < num_points:
            random_x = np.random.uniform(min_x, max_x)
            random_y = np.random.uniform(min_y, max_y)
            point = Point(random_x, random_y)
            if self.polygon.contains(point):
                points.append(point)

        self.points = points
        return points

    def convertPointsCoordinates(self, points=None):
        if points is None:
            points = self.points

        # Converting point geometry to plain coordinates
        plain_points = [[point.x, point.y] for point in points]
        self.plain_points = plain_points
        return plain_points


    def clusterPoints(self, n_clusters=None, plain_points=None):
        if n_clusters is None:
            n_clusters = self.n_clusters
        
        if plain_points is None:
            plain_points = self.plain_points

        kmeans = KMeans(n_clusters=n_clusters)
        kmeans.fit(plain_points)

        # Get cluster labels
        cluster_labels = kmeans.labels_

        # Create empty lists to store points for each cluster
        cluster_points = [[] for _ in range(n_clusters)]

        # Separate points into clusters based on labels
        for point_idx, label in enumerate(cluster_labels):
            cluster_points[label].append(plain_points[point_idx])

        self.cluster_labels = cluster_labels
        self.cluster_points = cluster_points

        return cluster_points, cluster_labels

    def convexHulls(self, cluster_points=None):
        if cluster_points is None:
            cluster_points = self.cluster_points

        # Get convex_hulls of clusters
        convex_hulls = [MultiPoint(x).convex_hull for x in cluster_points]

        self.convex_hulls = convex_hulls

    def convexHullsCentroids(self, convex_hulls=None):
        if convex_hulls is None:
            convex_hulls = self.convex_hulls
        # Get Centroid of convex_hulls
        convex_hulls_centroids = [x.centroid for x in convex_hulls]

        self.convex_hulls_centroids = convex_hulls_centroids
        return convex_hulls_centroids

    def voronoiPolygon(self, convex_hulls_centroids=None):
        if convex_hulls_centroids is None:
            convex_hulls_centroids = self.convex_hulls_centroids
        # Get voronoi for given centroids
        voronoi_polygons = list(voronoi_diagram(MultiPoint([centroid for centroid in convex_hulls_centroids])).geoms)

        self.voronoi_polygons = voronoi_polygons
        return voronoi_polygons

    def makeIntersection(self, polygon=None, voronoi_polygons=None):
        if polygon is None:
            polygon = self.polygon

        if voronoi_polygons is None:
            voronoi_polygons = self.voronoi_polygons

        # Perform Intersection with main polygon for alignment
        aligned_polygon = MultiPolygon([x.buffer(0).intersection(polygon) for x in voronoi_polygons])

        lines = []
        for poly in aligned_polygon.geoms:
            lines.append(poly.boundary)

        self.aligned_polygon = aligned_polygon
        return aligned_polygon