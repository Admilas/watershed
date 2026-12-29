FROM python:3.12-slim
WORKDIR /app
# rasterio's bundled GDAL needs libexpat, which the slim image leaves out
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /app/
RUN pip3 install --no-cache-dir -r requirements.txt
COPY server.py catchment.py hydro.py snowcover.py /app/
COPY static /app/static
COPY flow /app/flow
# Compile the numba kernels into the image so the first request is fast
RUN python3 -c "import numpy as np, hydro; z = np.random.rand(8, 8); v = np.ones_like(z, bool); \
f = hydro.flow_directions(hydro.fill_depressions(z, v), v, 1.0, 1.0); hydro.accumulation(f); hydro.upstream_mask(f, 4, 4)"
# Fail the build, not the first request, if any import is broken
RUN python3 -c "import server"
EXPOSE 8080
CMD ["python", "server.py", "--host", "::"]
