export function isHttpsSource(value: string) {
  if (!/^https:\/\/[^/]/i.test(value) || /[\s\\]/.test(value)) return false;
  try {
    const url = new URL(value);
    const host = url.hostname.replace(/\.$/, '');
    return (host.includes('.') || host.startsWith('[')) && !url.username && !url.password && !url.port;
  } catch {
    return false;
  }
}

export function publicSourceUrl(value: string) {
  const url = /^(?:[a-z\d-]+\.)+[a-z\d-]{2,63}$/i.test(value) ? `https://${value}/` : value;
  return isHttpsSource(url) ? url : '';
}
