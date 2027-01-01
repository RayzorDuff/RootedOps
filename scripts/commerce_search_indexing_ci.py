#!/usr/bin/env python3
"""Search texts and hidden-product indexing in the disposable WooCommerce fixture (MushroomProcess #200).

Called by commerce_woo_webhook_ci.sh while its web server runs. Synthetic products only; removes what it adds.
"""
import json
import os
import re
import subprocess
import urllib.request

BASE = 'http://127.0.0.1:8100'
OPTION = 'rootedops_noindex_hidden_products'
CREATE = """
$made = array();
foreach (array('open' => 'visible', 'concealed' => 'hidden', 'manual' => 'visible') as $name => $visibility) {
    $product = new WC_Product_Simple();
    $product->set_name('Synthetic indexing ' . $name);
    $product->set_regular_price('5'); $product->set_status('publish');
    $product->set_short_description('Generated summary');
    $product->set_catalog_visibility($visibility);
    $product->update_meta_data('_rootedops_seo_title', 'ERP title ' . $name);
    $product->update_meta_data('_rootedops_seo_description', 'ERP description ' . $name);
    if ($name === 'manual') { $product->update_meta_data('rank_math_robots', array('noindex')); }
    $made[$name] = array('id' => $product->save(), 'url' => get_permalink($product->get_id()));
}
echo 'PRODUCTS=' . wp_json_encode($made);
"""


def wp(*args):
    return subprocess.run([os.environ['COMMERCE_WP_CLI'], *args], check=True, text=True, stdout=subprocess.PIPE).stdout


def get(url):
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read().decode()


def tags(url, name):
    return [re.search(r'content=["\']([^"\']*)', tag)[1]
            for tag in re.findall(r'<meta\b[^>]*>', get(url)) if re.search(rf'name=["\']{name}["\']', tag)]


def main():
    assert os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('COMMERCE_STAGING_ONLY') == '1'
    products = json.loads(wp('eval', CREATE).split('PRODUCTS=', 1)[1])

    def state(sitemap):
        """Per product: is it noindex, and is it in the sitemap?"""
        listed = re.findall(r'<loc>(.*?)</loc>', get(sitemap))
        result = {}
        for name, product in products.items():
            assert tags(product['url'], 'description') == [f'ERP description {name}'], name
            assert f'<title>ERP title {name}</title>' in get(product['url']), name
            robots = tags(product['url'], 'robots')
            assert len(robots) <= 1, (name, robots)
            result[name] = ('noindex' in ''.join(robots), product['url'].replace('&', '&#038;') in listed or product['url'] in listed)
        return result

    def visibility(name, value):
        wp('eval', f"$p = wc_get_product({products[name]['id']}); $p->set_catalog_visibility('{value}'); $p->save();")

    indexed, excluded = (False, True), (True, False)
    core = BASE + '/?sitemap=posts&sitemap-subtype=product&paged=1'
    assert state(core) == dict.fromkeys(products, indexed), state(core)
    wp('option', 'update', OPTION, 'yes')
    assert state(core) == {'open': indexed, 'concealed': excluded, 'manual': indexed}, state(core)
    wp('option', 'delete', OPTION)

    # Rank Math loads nothing until its account step is completed or skipped. This is its own skip setting.
    wp('option', 'update', 'rank_math_registration_skip', '1')
    wp('plugin', 'install', '/fixture/rank-math.zip', '--activate')
    rank = BASE + '/?sitemap=product'
    # Rank Math alone indexes hidden products. Its cached sitemap must follow the option and each change.
    assert state(rank) == {'open': indexed, 'concealed': indexed, 'manual': excluded}, state(rank)
    wp('option', 'update', OPTION, 'yes')
    assert state(rank) == {'open': indexed, 'concealed': excluded, 'manual': excluded}, state(rank)
    visibility('concealed', 'visible')
    visibility('open', 'hidden')
    assert state(rank) == {'open': excluded, 'concealed': indexed, 'manual': excluded}, state(rank)
    wp('option', 'delete', OPTION)
    assert state(rank) == {'open': indexed, 'concealed': indexed, 'manual': excluded}, state(rank)

    wp('plugin', 'deactivate', 'seo-by-rank-math')
    wp('plugin', 'delete', 'seo-by-rank-math')
    wp('option', 'delete', 'rank_math_registration_skip')
    for product in products.values():
        wp('post', 'delete', str(product['id']), '--force')
    print('Search texts and hidden-product indexing passed with WordPress and Rank Math')


if __name__ == '__main__':
    main()
