<footer class="dank-footer">
	<div class="dank-shell dank-footer-inner">
		<a class="dank-brand" href="<?php echo esc_url( home_url( '/' ) ); ?>">
			<img src="<?php echo esc_url( get_theme_file_uri( 'assets/logo.png' ) ); ?>" alt="Dank Mushrooms" width="777" height="200" loading="lazy">
		</a>
		<p>Johnstown, Colorado</p>
		<ul>
			<?php // Dank storefront policy links.
			$shipping_policy = get_page_by_path( 'shipping-delivery-pickup' );
			$policy_links = array(
				'Shipping, delivery & pickup' => $shipping_policy ? $shipping_policy->ID : 0,
				'Returns, refunds & cancellations' => (int) get_option( 'woocommerce_refund_returns_page_id' ),
				'Terms of service' => (int) get_option( 'woocommerce_terms_page_id' ),
			);
			foreach ( $policy_links as $label => $page_id ) :
				if ( $page_id && 'publish' === get_post_status( $page_id ) ) : ?>
					<li><a href="<?php echo esc_url( get_permalink( $page_id ) ); ?>"><?php echo esc_html( $label ); ?></a></li>
				<?php endif;
			endforeach; ?>
			<li><a href="<?php echo esc_url( home_url( '/#contact' ) ); ?>">Contact</a></li>
			<?php if ( get_privacy_policy_url() ) : ?><li><a href="<?php echo esc_url( get_privacy_policy_url() ); ?>">Privacy</a></li><?php endif; ?>
		</ul>
	</div>
</footer>
<?php wp_footer(); ?>
</body>
</html>
