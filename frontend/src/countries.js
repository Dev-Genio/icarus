import world from 'world-atlas/countries-110m.json';

const countryLabels = {
  'United States of America': 'United States',
  'Dem. Rep. Congo': 'Democratic Republic of the Congo',
  'Central African Rep.': 'Central African Republic',
  'Bosnia and Herz.': 'Bosnia and Herzegovina',
};
const countries = new Map(world.objects.countries.geometries.flatMap(({ properties: { name } }) => {
  const label = countryLabels[name] || name;
  return [[name.toLowerCase(), label], [label.toLowerCase(), label]];
}));

// Stored locations use a country name or a place followed by its country.
export function countryForLocation(location) {
  const name = location?.split(',').at(-1).trim();
  return name ? countries.get(name.toLowerCase()) : undefined;
}
