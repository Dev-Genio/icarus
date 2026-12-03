import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { geoDistance, geoGraticule10, geoNaturalEarth1, geoOrthographic, geoPath } from 'd3-geo';
import { merge, mesh } from 'topojson-client';
import world from './map-data/countries-india.topo.json';
import Icon from './icons';
import { trackAction } from './privacy';

const land = merge(world, world.objects.countries.geometries);
const borders = mesh(world, world.objects.countries, (a, b) => a !== b);
const grid = geoGraticule10();
const sphere = { type: 'Sphere' };
const HOME = [-34, 25];
const HOME_CAMERA = { center: HOME, zoom: 1 };
const FLAT_ORIGIN = [0, 0];
const FLAT_HOME = { zoom: 1, offset: FLAT_ORIGIN, anchor: null };
const GLOBE_FOCUS_ZOOM = 1.65;
const FLAT_FOCUS_ZOOM = 4.5;
const FLAT_MAX_ZOOM = 12;
const FLAT_ZOOM_STEP = 1.5;
const MAP_SENTIMENTS = [['', 'All'], ['positive', 'Positive'], ['neutral', 'Neutral'], ['negative', 'Negative']];
const clamp = (value, low, high) => Math.min(high, Math.max(low, value));
const wrapLongitude = lon => ((lon + 180) % 360 + 360) % 360 - 180;
const flatPanLimit = zoom => Math.min(1, (zoom - 1) / 2);

function rotatedCenter([lon, lat], dx, dy, radius) {
  const degreesPerPixel = 180 / (Math.PI * Math.max(1, radius));
  return [
    wrapLongitude(lon - dx * degreesPerPixel),
    clamp(lat + dy * degreesPerPixel, -89, 89),
  ];
}

export function tone(event) {
  if (event.total <= (event.pending || 0)) return 'unrated';
  const { positive, negative, neutral } = event.counts;
  if (positive > negative && positive > neutral) return 'positive';
  if (negative > positive && negative > neutral) return 'negative';
  return 'neutral';
}

// Headlines referring to the same place share an anchor. Offset their pins so each remains selectable.
function placeMarkers(events, projection) {
  const groups = new Map();
  for (const event of events) {
    const key = `${event.lat},${event.lon}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(event);
  }
  return [...groups.values()].flatMap(group => {
    const [anchorX, anchorY] = projection([group[0].lon, group[0].lat]);
    return group.map((event, index) => {
      const angle = index * Math.PI * (3 - Math.sqrt(5));
      const radius = 12 * Math.sqrt(index);
      return { event, anchorX, anchorY, x: anchorX + Math.cos(angle) * radius, y: anchorY + Math.sin(angle) * radius };
    });
  });
}

export default function EventMap({ events, selected, focus, selectedLocation, onSelect,
  sentiment, onSentimentChange, showUnrated, view, markerMode = "news", t }) {
  const [{ center, zoom: globeZoom }, setGlobeCamera] = useState(HOME_CAMERA);
  const camera = useRef(HOME_CAMERA);
  const animation = useRef(null);
  const [{ zoom: flatZoom, offset: flatOffset, anchor: flatAnchor }, setFlatCamera] = useState(FLAT_HOME);
  const flat = view === 'flat';
  const [viewport, setViewport] = useState([760, 520]);
  const [dragging, setDragging] = useState(false);
  const root = useRef(null);
  const drag = useRef(null);
  const didDrag = useRef(false);
  const eventLat = selectedLocation?.lat;
  const eventLon = selectedLocation?.lon;
  const eventId = selectedLocation?.id;
  const flatZoomed = flat && flatZoom > 1;
  const canDrag = !flat || flatZoomed;

  const updateCamera = useCallback(next => {
    camera.current = next;
    setGlobeCamera(next);
  }, []);
  const stopFlight = useCallback(() => {
    cancelAnimationFrame(animation.current);
    animation.current = null;
  }, []);

  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      setViewport([entry.contentRect.width, entry.contentRect.height]);
    });
    observer.observe(root.current);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (flat || eventId || !focus || focus.lat == null || camera.current.zoom !== HOME_CAMERA.zoom) return;
    const location = [focus.lon, focus.lat];
    if (geoDistance(camera.current.center, location) > .05) {
      updateCamera({ ...camera.current, center: location });
    }
  }, [flat, focus, eventId, updateCamera]);

  useEffect(() => {
    if (flat || !eventId || camera.current.zoom !== HOME_CAMERA.zoom) return;
    const target = { center: [eventLon, eventLat], zoom: GLOBE_FOCUS_ZOOM };
    const { center: [startLon, startLat], zoom: startZoom } = camera.current;
    const longitudeDelta = wrapLongitude(eventLon - startLon);
    const latitudeDelta = eventLat - startLat;
    const zoomDelta = target.zoom - startZoom;
    if (!longitudeDelta && !latitudeDelta && !zoomDelta) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      updateCamera(target);
      return;
    }
    const duration = 620 + 2 * Math.max(Math.abs(longitudeDelta), Math.abs(latitudeDelta));
    const start = performance.now();
    function frame(now) {
      const progress = clamp((now - start) / duration, 0, 1);
      if (progress === 1) {
        animation.current = null;
        updateCamera(target);
        return;
      }
      const eased = progress * progress * (3 - 2 * progress);
      updateCamera({
        center: [wrapLongitude(startLon + longitudeDelta * eased), startLat + latitudeDelta * eased],
        zoom: startZoom + zoomDelta * eased,
      });
      animation.current = requestAnimationFrame(frame);
    }
    animation.current = requestAnimationFrame(frame);
    return stopFlight;
  }, [flat, eventId, eventLon, eventLat, focus, stopFlight, updateCamera]);

  useLayoutEffect(() => {
    if (!flat || !eventId) return;
    setFlatCamera(current => current.zoom > 1 ? current : {
      zoom: FLAT_FOCUS_ZOOM, offset: FLAT_ORIGIN, anchor: [eventLon, eventLat],
    });
  }, [flat, eventId, eventLat, eventLon, focus]);

  const [width, height] = viewport;
  const chartRadius = Math.min(width * 0.40, height * 0.38);
  const radius = chartRadius * globeZoom;
  const flatProjection = useMemo(() => {
    const map = geoNaturalEarth1().fitExtent(
      [[16, 76], [Math.max(17, width - 16), Math.max(77, height - 56)]], sphere,
    );
    if (flatZoom === 1) return map;
    const fittedCenter = map.translate();
    map.scale(map.scale() * flatZoom);
    if (!flatAnchor) {
      return map.translate([fittedCenter[0] + width * flatOffset[0], fittedCenter[1] + height * flatOffset[1]]);
    }
    map.rotate([-flatAnchor[0], 0]).translate([0, 0]);
    const [x, y] = map(flatAnchor);
    return map.translate([width * (.5 + flatOffset[0]) - x, height * (.53 + flatOffset[1]) - y]);
  }, [width, height, flatAnchor, flatZoom, flatOffset]);
  const globeProjection = useMemo(() => geoOrthographic().translate([width / 2, height * .51]).scale(radius)
    .rotate([-center[0], -center[1]]).precision(.45), [width, height, radius, center]);
  const projection = flat ? flatProjection : globeProjection;
  const [shape, gridPath, landPath, bordersPath] = useMemo(() => {
    const path = geoPath(projection);
    return [path(sphere), path(grid), path(land), path(borders)];
  }, [projection]);
  const visible = events.filter(event => event.lat != null && event.lon != null
    && (flat || geoDistance(center, [event.lon, event.lat]) < Math.PI / 2 - .025));
  const markers = placeMarkers(visible, projection).filter(({ x, y }) =>
    x >= 0 && x <= width && y >= 0 && y <= height);

  function changeZoom(delta) {
    stopFlight();
    updateCamera({ ...camera.current, zoom: clamp(camera.current.zoom + delta, .75, 1.9) });
  }

  function resetView() {
    stopFlight();
    updateCamera(focus ? { center: [focus.lon, focus.lat], zoom: 1 } : HOME_CAMERA);
  }

  function changeFlatZoom(factor) {
    setFlatCamera(current => {
      const zoom = clamp(current.zoom * factor, 1, FLAT_MAX_ZOOM);
      if (zoom === 1) return FLAT_HOME;
      const limit = flatPanLimit(zoom);
      const offset = current.offset.map(value => clamp(value * zoom / current.zoom, -limit, limit));
      return { ...current, zoom, offset };
    });
  }

  function resetFlatView() {
    setFlatCamera(FLAT_HOME);
  }

  function panFlat([x, y], dx, dy) {
    const limit = flatPanLimit(flatZoom);
    const offset = [clamp(x + dx / width, -limit, limit), clamp(y + dy / height, -limit, limit)];
    setFlatCamera(current => ({ ...current, offset }));
  }

  function start(event) {
    if (event.button !== 0 || drag.current) return;
    didDrag.current = false;
    drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY, flatOffset };
    event.currentTarget.setPointerCapture(event.pointerId);
  }
  function pointerMove(event) {
    const origin = drag.current;
    if (origin?.id !== event.pointerId) return;
    const dx = event.clientX - origin.x;
    const dy = event.clientY - origin.y;
    if (!didDrag.current && Math.hypot(dx, dy) < 4) return;
    if (!didDrag.current) {
      stopFlight();
      origin.camera = camera.current;
      origin.radius = chartRadius * origin.camera.zoom;
    }
    didDrag.current = true;
    setDragging(true);
    if (flatZoomed) panFlat(origin.flatOffset, dx, dy);
    else updateCamera({ ...origin.camera, center: rotatedCenter(origin.camera.center, dx, dy, origin.radius) });
  }
  function stop(event) {
    if (drag.current?.id !== event.pointerId) return;
    drag.current = null;
    setDragging(false);
  }
  function selectMarker(event) {
    if (canDrag && didDrag.current) return;
    const bounds = event.currentTarget.getBoundingClientRect();
    const x = event.clientX - bounds.left;
    const y = event.clientY - bounds.top;
    let closest;
    let distance = 15;
    for (const { event: candidate, x: px, y: py } of markers) {
      const d = Math.hypot(px - x, py - y);
      if (d < distance) {
        distance = d;
        closest = candidate;
      }
    }
    if (closest) openMarker(closest);
  }

  function openMarker(event) {
    trackAction('story_marker');
    onSelect(event, false);
  }
  function keyMove(event) {
    const direction = { ArrowLeft: [42, 0], ArrowRight: [-42, 0], ArrowUp: [0, 32], ArrowDown: [0, -32] }[event.key];
    if (direction) {
      event.preventDefault();
      if (flatZoomed) panFlat(flatOffset, ...direction);
      else {
        stopFlight();
        const { center, zoom } = camera.current;
        updateCamera({ center: rotatedCenter(center, ...direction, chartRadius * zoom), zoom });
      }
    }
  }

  return <div className="globe" ref={root}>
    {markerMode === "news" ? <div className="map-legend" role="group" aria-label={t('Filter map by sentiment')}>
      {(showUnrated ? [...MAP_SENTIMENTS, ['unrated', 'Awaiting review']] : MAP_SENTIMENTS)
        .map(([value, label]) => <button type="button" key={value} data-analytics="map_sentiment" className={value || undefined}
          aria-pressed={sentiment === value} onClick={() => onSentimentChange(value)}>{t(label)}</button>)}
    </div> : <div className="map-legend discovery-marker-key">
      <span>{t(markerMode === "trends" ? "Dots show search trends" : "Dots show hashtags by linked story region")}</span>
    </div>}
    <svg className={`map ${flat ? 'map-flat' : 'map-globe'}${canDrag ? ' map-pannable' : ''}${dragging && canDrag ? ' dragging' : ''}`}
      viewBox={`0 0 ${width} ${height}`} tabIndex={canDrag ? 0 : undefined} role="group"
      aria-label={t(flatZoomed ? 'Event map. Use arrow keys to pan and Tab to reach event markers.' :
        flat ? 'Event map. Use Tab to reach event markers.' : 'Event globe. Use arrow keys to rotate and Tab to reach event markers.')}
      onClick={selectMarker} onKeyDown={canDrag ? keyMove : undefined}
      onPointerDown={canDrag ? start : undefined} onPointerMove={canDrag ? pointerMove : undefined}
      onPointerUp={stop} onPointerCancel={stop} onLostPointerCapture={stop}>
      <defs>
        <radialGradient id="ocean" cx="41%" cy="36%" r="68%">
          <stop stopColor="var(--ocean-center, #3c3830)"/><stop offset=".70" stopColor="var(--ocean-middle, #26241f)"/><stop offset="1" stopColor="var(--ocean-edge, #161512)"/>
        </radialGradient>
        <radialGradient id="land" cx="38%" cy="26%" r="77%">
          <stop stopColor="var(--land-center, #ddd1b8)"/><stop offset=".60" stopColor="var(--land-middle, #a39883)"/><stop offset="1" stopColor="var(--land-edge, #665e52)"/>
        </radialGradient>
        <radialGradient id="globe-shade">
          <stop offset=".76" stopColor="var(--globe-shade, #171410)" stopOpacity="0"/>
          <stop offset="1" stopColor="var(--globe-shade, #171410)" stopOpacity=".55"/>
        </radialGradient>
      </defs>
      {!flat && <g className="cartographic-rings" aria-hidden="true">
        <circle cx={width / 2} cy={height * .51} r={radius + 8}/>
        <circle cx={width / 2} cy={height * .51} r={radius + 21}/>
      </g>}
      {!flat && <path d={shape} className="atmosphere"/>}
      <path d={shape} fill="url(#ocean)"/>
      <path d={gridPath} className="graticule"/>
      <path d={landPath} className="land" fill="url(#land)"/>
      <path d={bordersPath} className="borders"/>
      <path d={shape} fill="url(#globe-shade)" className="globe-outline"/>
      {markers.filter(marker => marker.x !== marker.anchorX || marker.y !== marker.anchorY).map(({ event, x, y, anchorX, anchorY }) =>
        <line className="marker-leader" key={event.id} x1={anchorX} y1={anchorY} x2={x} y2={y}/>)}
      {[...markers].sort((a, b) => Number(a.event.id === selected) - Number(b.event.id === selected)).map(({ event, x, y }) => {
        const active = event.id === selected;
        return <g key={event.id} transform={`translate(${x},${y})`} className={`marker ${markerMode === "news" ? tone(event) : "discovery-marker"} ${active ? 'current' : ''}`}
          data-marker role="button" tabIndex={0} aria-label={`${event.display_title ?? event.title}, ${event.location}`}
          aria-pressed={active} onKeyDown={key => {
            if (key.key === 'Enter' || key.key === ' ') { key.preventDefault(); openMarker(event); }
          }}>
          <title>{event.display_title ?? event.title}</title>
          <circle r={13} className="hit"/>
          <circle r={active ? 12 : 8} className="marker-halo"/>
          <circle r={active ? 5.3 : 4} className="marker-core"/>
        </g>;
      })}
      {markers.filter(({ event }) => event.id === selected).map(({ event, x, y }) => {
        const city = event.markerLabel || (event.location || '').split(',')[0];
        const labelWidth = Math.min(128, city.length * 7.2 + 20);
        const labelX = clamp(x + 15, 8, width - labelWidth - 8);
        return <g key={event.id} transform={`translate(${labelX},${Math.max(52, y - 28)})`} className="map-label">
          <rect width={labelWidth} height={24} rx={5}/><text x={10} y={16}>{city.slice(0, 17)}</text>
        </g>;
      })}
    </svg>
    {!flat && <div className="map-controls">
      <button type="button" data-analytics="map_zoom" aria-label={t('Zoom in')} title={t('Zoom in')} disabled={globeZoom >= 1.9} onClick={() => changeZoom(.2)}><Icon name="plus" size={17}/></button>
      <button type="button" data-analytics="map_zoom" aria-label={t('Zoom out')} title={t('Zoom out')} disabled={globeZoom <= .75} onClick={() => changeZoom(-.2)}><Icon name="minus" size={17}/></button>
      <button type="button" data-analytics="map_reset" aria-label={t('Reset globe view')} title={t('Reset globe view')} onClick={resetView}><Icon name="compassRose" size={27}/></button>
    </div>}
    {flat && <div className="map-controls">
      <button type="button" data-analytics="map_zoom" aria-label={t('Zoom in')} title={t('Zoom in')} disabled={flatZoom >= FLAT_MAX_ZOOM}
        onClick={() => changeFlatZoom(FLAT_ZOOM_STEP)}><Icon name="plus" size={17}/></button>
      <button type="button" data-analytics="map_zoom" aria-label={t('Zoom out')} title={t('Zoom out')} disabled={!flatZoomed}
        onClick={() => changeFlatZoom(1 / FLAT_ZOOM_STEP)}><Icon name="minus" size={17}/></button>
      <button type="button" data-analytics="map_reset" aria-label={t('Show world map')} title={t('Show world map')} disabled={!flatZoomed}
        onClick={resetFlatView}><Icon name="compassRose" size={27}/></button>
    </div>}
    {canDrag && <span className="map-hint">{t(flat ? 'Drag to pan' : 'Drag to rotate')}</span>}
  </div>;
}
